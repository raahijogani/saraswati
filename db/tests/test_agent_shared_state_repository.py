"""PostgreSQL integration tests for AgentSharedStateRepository and persistence foundation."""

import copy
from dataclasses import FrozenInstanceError
from datetime import datetime, timedelta, timezone, tzinfo
import subprocess
import uuid
import pytest
from sqlalchemy import inspect, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from saraswati_db.agent_shared_state_repository import (
    DEFAULT_LIST_LIMIT,
    ERROR_CONCEPT_NOT_FOUND,
    ERROR_FORBIDDEN_CONTENT,
    ERROR_INVALID_CONCEPT_ID,
    ERROR_INVALID_JOB_ID,
    ERROR_INVALID_LIMIT,
    ERROR_INVALID_MESSAGE_ID,
    ERROR_INVALID_MESSAGE_TYPE,
    ERROR_INVALID_METADATA,
    ERROR_INVALID_OBSERVATION_TYPE,
    ERROR_INVALID_OWNER_ID,
    ERROR_INVALID_PAYLOAD,
    ERROR_INVALID_RECIPIENT,
    ERROR_INVALID_ROLE,
    ERROR_INVALID_STATE_ID,
    ERROR_INVALID_STATE_KEY,
    ERROR_INVALID_STATUS,
    ERROR_INVALID_SUMMARY,
    ERROR_INVALID_TIMESTAMP,
    ERROR_INVALID_VERSION,
    ERROR_JOB_NOT_FOUND,
    ERROR_MESSAGE_NOT_FOUND,
    ERROR_STALE_WRITE_CONFLICT,
    ERROR_STATE_NOT_FOUND,
    MAX_HISTORY_ENTRIES,
    MAX_LIST_LIMIT,
    AgentMessageNotFoundError,
    AgentMessageSnapshot,
    AgentMessageStatus,
    AgentObservationSnapshot,
    AgentRole,
    AgentSharedStateNotFoundError,
    AgentSharedStateRepository,
    AgentSharedStateRepositoryError,
    AgentSharedStateSnapshot,
    AgentSharedStateValidationError,
    StaleWriteConflictError,
    VALID_MESSAGE_STATUSES,
    VALID_MESSAGE_TYPES,
    VALID_OBSERVATION_TYPES,
    VALID_ROLES,
)
from saraswati_db.models import (
    AgentJob,
    AgentJobStatus,
    AgentMessage,
    AgentSharedState,
    Concept,
    User,
)


def create_user(db_session: Session) -> User:
    """Helper to create a user in the test database."""
    user = User(id=uuid.uuid4())
    db_session.add(user)
    db_session.flush()
    return user


def create_concept(db_session: Session, owner_id: uuid.UUID, title: str = "Test Concept") -> Concept:
    """Helper to create a concept node."""
    concept = Concept(id=uuid.uuid4(), owner_id=owner_id, title=title)
    db_session.add(concept)
    db_session.flush()
    return concept


def create_agent_job(
    db_session: Session,
    owner_id: uuid.UUID,
    role: str = "teacher",
    max_turns: int = 10,
    max_tokens: int = 2048,
) -> AgentJob:
    """Helper to create an agent job."""
    job = AgentJob(
        id=uuid.uuid4(),
        owner_id=owner_id,
        role=role,
        status=AgentJobStatus.RUNNING.value,
        max_turns=max_turns,
        max_requested_output_tokens=max_tokens,
    )
    db_session.add(job)
    db_session.flush()
    return job


# =============================================================================
# 1. Basic CRUD, Defaults, and Immutability
# =============================================================================

def test_set_node_state_creation_and_immutability(db_session):
    """Test creating a shared node state yields expected defaults and frozen projection."""
    user = create_user(db_session)
    concept = create_concept(db_session, user.id)
    job = create_agent_job(db_session, user.id, role="teacher")

    repo = AgentSharedStateRepository(db_session, user.id)
    snapshot = repo.set_node_state(
        concept_id=concept.id,
        job_id=job.id,
        summary="Learner grasped core intuition but struggled with formal proof.",
        observation_type="observation",
        state_reference={"dimension": "formal_derivation", "confidence": 0.4},
        metadata={"tags": ["intro"]},
    )

    assert snapshot.owner_id == user.id
    assert snapshot.concept_id == concept.id
    assert snapshot.job_id == job.id
    assert snapshot.state_key == "default"
    assert snapshot.version == 1
    assert snapshot.observation_type == "observation"
    assert snapshot.summary == "Learner grasped core intuition but struggled with formal proof."
    assert snapshot.observation == snapshot.summary
    assert snapshot.state_reference == {"dimension": "formal_derivation", "confidence": 0.4}
    assert snapshot.metadata == {"tags": ["intro"]}
    assert snapshot.history == ()
    assert isinstance(snapshot.created_at, datetime)
    assert isinstance(snapshot.updated_at, datetime)

    # Immutability check: modifying attributes must fail
    with pytest.raises(FrozenInstanceError):
        snapshot.summary = "New summary"

    with pytest.raises(FrozenInstanceError):
        snapshot.version = 2


def test_record_observation_alias(db_session):
    """Test record_observation is a valid alias for set_node_state."""
    user = create_user(db_session)
    concept = create_concept(db_session, user.id)
    job = create_agent_job(db_session, user.id, role="prober")

    repo = AgentSharedStateRepository(db_session, user.id)
    snapshot = repo.record_observation(
        concept_id=concept.id,
        job_id=job.id,
        summary="Observation via alias",
        observation_type="prerequisite_gap",
    )

    assert snapshot.version == 1
    assert snapshot.observation_type == "prerequisite_gap"
    assert snapshot.summary == "Observation via alias"


def test_set_node_state_update_increments_version_and_records_history(db_session):
    """Sequential valid updates increment version and record immutable history snapshots."""
    user = create_user(db_session)
    concept = create_concept(db_session, user.id)
    job1 = create_agent_job(db_session, user.id, role="teacher")
    job2 = create_agent_job(db_session, user.id, role="assessor")

    repo = AgentSharedStateRepository(db_session, user.id)

    # v1
    snap1 = repo.set_node_state(
        concept_id=concept.id,
        job_id=job1.id,
        summary="Initial observation v1",
        observation_type="observation",
        state_reference={"score": 1},
    )
    assert snap1.version == 1
    assert len(snap1.history) == 0

    # v2
    snap2 = repo.set_node_state(
        concept_id=concept.id,
        job_id=job2.id,
        summary="Updated observation v2",
        observation_type="misconception",
        state_reference={"score": 2},
        expected_version=1,
    )
    assert snap2.version == 2
    assert snap2.job_id == job2.id
    assert snap2.observation_type == "misconception"
    assert len(snap2.history) == 1
    h0 = snap2.history[0]
    assert isinstance(h0, AgentObservationSnapshot)
    assert h0.version == 1
    assert h0.job_id == job1.id
    assert h0.observation_type == "observation"
    assert h0.summary == "Initial observation v1"
    assert h0.state_reference == {"score": 1}

    # v3
    snap3 = repo.set_node_state(
        concept_id=concept.id,
        job_id=job1.id,
        summary="Final observation v3",
        observation_type="mastery_signal",
        expected_version=2,
    )
    assert snap3.version == 3
    assert len(snap3.history) == 2
    assert snap3.history[1].version == 2
    assert snap3.history[1].summary == "Updated observation v2"


def test_get_node_state_by_concept_and_by_id(db_session):
    """Retrieval by concept_id and state_id succeeds, non-existent entities raise NotFoundError."""
    user = create_user(db_session)
    concept = create_concept(db_session, user.id)
    job = create_agent_job(db_session, user.id)

    repo = AgentSharedStateRepository(db_session, user.id)
    created = repo.set_node_state(
        concept_id=concept.id,
        job_id=job.id,
        summary="Test state",
    )

    by_concept = repo.get_node_state(concept.id)
    assert by_concept.id == created.id

    by_id = repo.get_node_state_by_id(created.id)
    assert by_id.id == created.id

    with pytest.raises(AgentSharedStateNotFoundError) as exc:
        repo.get_node_state(uuid.uuid4())
    assert str(exc.value) == ERROR_STATE_NOT_FOUND

    with pytest.raises(AgentSharedStateNotFoundError) as exc:
        repo.get_node_state_by_id(uuid.uuid4())
    assert str(exc.value) == ERROR_STATE_NOT_FOUND


# =============================================================================
# 2. Stale Write Conflict (Optimistic Concurrency)
# =============================================================================

def test_stale_write_conflict_detected_on_concurrent_updates(db_session):
    """Two agents reading version 1 race to update; the stale writer must fail."""
    user = create_user(db_session)
    concept = create_concept(db_session, user.id)
    agent1_job = create_agent_job(db_session, user.id, role="teacher")
    agent2_job = create_agent_job(db_session, user.id, role="prober")

    repo = AgentSharedStateRepository(db_session, user.id)

    # Initial state written: v1
    repo.set_node_state(
        concept_id=concept.id,
        job_id=agent1_job.id,
        summary="Base state v1",
    )

    # Agent 1 updates with expected_version=1 -> succeeds, version is now 2
    repo.set_node_state(
        concept_id=concept.id,
        job_id=agent1_job.id,
        summary="Agent 1 state v2",
        expected_version=1,
    )

    # Agent 2 attempts to write with stale expected_version=1 -> must raise StaleWriteConflictError
    with pytest.raises(StaleWriteConflictError) as exc:
        repo.set_node_state(
            concept_id=concept.id,
            job_id=agent2_job.id,
            summary="Agent 2 stale write",
            expected_version=1,
        )
    assert str(exc.value) == ERROR_STALE_WRITE_CONFLICT

    # Verify state in DB remains version 2 from Agent 1
    current = repo.get_node_state(concept.id)
    assert current.version == 2
    assert current.summary == "Agent 1 state v2"


def test_stale_write_conflict_on_initial_creation_with_nonzero_expected_version(db_session):
    """Setting node state for non-existent node expecting version > 0 raises StaleWriteConflictError."""
    user = create_user(db_session)
    concept = create_concept(db_session, user.id)
    job = create_agent_job(db_session, user.id)

    repo = AgentSharedStateRepository(db_session, user.id)
    with pytest.raises(StaleWriteConflictError) as exc:
        repo.set_node_state(
            concept_id=concept.id,
            job_id=job.id,
            summary="Expecting existing row",
            expected_version=1,
        )
    assert str(exc.value) == ERROR_STALE_WRITE_CONFLICT


# =============================================================================
# 3. Two-Agent Message Exchange
# =============================================================================

def test_two_agent_exchange_node_observation(db_session):
    """Two runtime agents exchange a node observation, verify receipt and acknowledgment."""
    user = create_user(db_session)
    concept = create_concept(db_session, user.id, "Calculus Chain Rule")
    teacher_job = create_agent_job(db_session, user.id, role="teacher")
    assessor_job = create_agent_job(db_session, user.id, role="assessor")

    repo = AgentSharedStateRepository(db_session, user.id)

    # Step 1: Teacher observes a misconception on the concept node
    state_snap = repo.set_node_state(
        concept_id=concept.id,
        job_id=teacher_job.id,
        observation_type="misconception",
        summary="Learner forgot inner derivative in nested chain rule.",
        state_reference={"difficulty": "medium", "substep": "inner_derivative"},
    )
    assert state_snap.version == 1

    # Step 2: Teacher sends a message to Assessor referencing concept and state
    msg_sent = repo.send_message(
        sender_job_id=teacher_job.id,
        sender_role="teacher",
        recipient_role="assessor",
        recipient_job_id=assessor_job.id,
        concept_id=concept.id,
        state_id=state_snap.id,
        message_type="observation",
        summary="Observed inner derivative gap on Chain Rule. Please assess formally.",
        payload={"recommended_probe": "nested_polynomial"},
    )
    assert msg_sent.status == "unread"
    assert msg_sent.sender_role == "teacher"
    assert msg_sent.recipient_role == "assessor"
    assert msg_sent.recipient_job_id == assessor_job.id
    assert msg_sent.concept_id == concept.id
    assert msg_sent.state_id == state_snap.id

    # Step 3: Assessor queries unread messages for role assessor
    inbox = repo.list_messages(recipient_role="assessor", status="unread")
    assert len(inbox) == 1
    received_msg = inbox[0]
    assert received_msg.id == msg_sent.id

    # Step 4: Assessor retrieves the referenced shared node state
    node_state = repo.get_node_state_by_id(received_msg.state_id)
    assert node_state.concept_id == concept.id
    assert node_state.observation_type == "misconception"

    # Step 5: Assessor marks message as read
    read_msg = repo.update_message_status(received_msg.id, "read")
    assert read_msg.status == "read"
    assert read_msg.is_read is True

    # Step 6: Assessor replies to Teacher
    reply = repo.send_message(
        sender_job_id=assessor_job.id,
        sender_role="assessor",
        recipient_role="teacher",
        recipient_job_id=teacher_job.id,
        concept_id=concept.id,
        message_type="response",
        summary="Assessment confirmed gap. Recommending targeted practice.",
    )
    assert reply.sender_role == "assessor"
    assert reply.recipient_role == "teacher"

    # Step 7: Teacher lists messages for recipient_role="teacher"
    teacher_inbox = repo.list_messages(recipient_role="teacher")
    assert len(teacher_inbox) == 1
    assert teacher_inbox[0].id == reply.id

    # Step 8: Assessor acknowledges original message
    ack_msg = repo.update_message_status(received_msg.id, "acknowledged")
    assert ack_msg.status == "acknowledged"


def test_two_agent_exchange_broadcast_role(db_session):
    """Message sent with recipient_role='all' is visible to any recipient filter."""
    user = create_user(db_session)
    planner_job = create_agent_job(db_session, user.id, role="planner")

    repo = AgentSharedStateRepository(db_session, user.id)
    msg = repo.send_message(
        sender_job_id=planner_job.id,
        sender_role="planner",
        recipient_role="all",
        summary="Global plan re-anchored at concept A",
    )

    # Prober inbox includes broadcast
    prober_msgs = repo.list_messages(recipient_role="prober")
    assert any(m.id == msg.id for m in prober_msgs)

    # Teacher inbox includes broadcast
    teacher_msgs = repo.list_messages(recipient_role="teacher")
    assert any(m.id == msg.id for m in teacher_msgs)


# =============================================================================
# 4. Owner Isolation
# =============================================================================

def test_owner_isolation_node_states(db_session):
    """User 2 cannot read, modify, or list User 1's shared states."""
    user1 = create_user(db_session)
    user2 = create_user(db_session)

    c1 = create_concept(db_session, user1.id)
    j1 = create_agent_job(db_session, user1.id)
    j2 = create_agent_job(db_session, user2.id)

    repo1 = AgentSharedStateRepository(db_session, user1.id)
    repo2 = AgentSharedStateRepository(db_session, user2.id)

    s1 = repo1.set_node_state(
        concept_id=c1.id,
        job_id=j1.id,
        summary="User 1 private state",
    )

    # User 2 cannot access by concept_id
    with pytest.raises(AgentSharedStateNotFoundError):
        repo2.get_node_state(c1.id)

    # User 2 cannot access by state_id
    with pytest.raises(AgentSharedStateNotFoundError):
        repo2.get_node_state_by_id(s1.id)

    # User 2 list returns empty
    assert repo2.list_node_states() == []

    # User 2 cannot update User 1's concept state
    with pytest.raises(AgentSharedStateNotFoundError):
        repo2.set_node_state(
            concept_id=c1.id,
            job_id=j2.id,
            summary="User 2 illicit update",
        )


def test_owner_isolation_messages(db_session):
    """User 2 cannot see, read, or update User 1's inter-agent messages."""
    user1 = create_user(db_session)
    user2 = create_user(db_session)

    j1 = create_agent_job(db_session, user1.id, role="teacher")
    j2 = create_agent_job(db_session, user2.id, role="teacher")

    repo1 = AgentSharedStateRepository(db_session, user1.id)
    repo2 = AgentSharedStateRepository(db_session, user2.id)

    m1 = repo1.send_message(
        sender_job_id=j1.id,
        sender_role="teacher",
        recipient_role="assessor",
        summary="User 1 private message",
    )

    # User 2 cannot get message
    with pytest.raises(AgentMessageNotFoundError):
        repo2.get_message(m1.id)

    # User 2 cannot list User 1's message
    assert repo2.list_messages(recipient_role="assessor") == []

    # User 2 cannot update message status
    with pytest.raises(AgentMessageNotFoundError):
        repo2.update_message_status(m1.id, "read")

    # User 2 cannot send message with User 1's job
    with pytest.raises(AgentSharedStateNotFoundError):
        repo2.send_message(
            sender_job_id=j1.id,
            sender_role="teacher",
            recipient_role="assessor",
            summary="Illicit sender job",
        )


# =============================================================================
# 5. Bounded History
# =============================================================================

def test_bounded_observation_history_trimmed_to_max(db_session):
    """History of observations for a concept is bounded to MAX_HISTORY_ENTRIES."""
    user = create_user(db_session)
    concept = create_concept(db_session, user.id)
    job = create_agent_job(db_session, user.id)

    repo = AgentSharedStateRepository(db_session, user.id)

    # Initial + 55 updates (total 56 versions)
    repo.set_node_state(concept_id=concept.id, job_id=job.id, summary="Init v1")
    for i in range(2, 57):
        repo.set_node_state(
            concept_id=concept.id,
            job_id=job.id,
            summary=f"Observation update v{i}",
            expected_version=i - 1,
        )

    final_snap = repo.get_node_state(concept.id)
    assert final_snap.version == 56
    # History must be capped at MAX_HISTORY_ENTRIES (50)
    assert len(final_snap.history) == MAX_HISTORY_ENTRIES
    # Oldest retained entry in history should be v6
    assert final_snap.history[0].version == 6
    assert final_snap.history[-1].version == 55


def test_bounded_list_limits_and_pagination(db_session):
    """List methods reject limits outside 1..500 and paginate properly."""
    user = create_user(db_session)
    job = create_agent_job(db_session, user.id, role="planner")
    repo = AgentSharedStateRepository(db_session, user.id)

    # Send 55 messages
    for i in range(55):
        repo.send_message(
            sender_job_id=job.id,
            sender_role="planner",
            recipient_role="assessor",
            summary=f"Message {i}",
        )

    # Default limit is 50
    default_list = repo.list_messages(recipient_role="assessor")
    assert len(default_list) == DEFAULT_LIST_LIMIT

    # Explicit bounded limit 10
    bounded_list = repo.list_messages(recipient_role="assessor", limit=10)
    assert len(bounded_list) == 10

    # Invalid limits rejected
    with pytest.raises(AgentSharedStateValidationError) as exc:
        repo.list_messages(limit=0)
    assert str(exc.value) == ERROR_INVALID_LIMIT

    with pytest.raises(AgentSharedStateValidationError) as exc:
        repo.list_messages(limit=501)
    assert str(exc.value) == ERROR_INVALID_LIMIT

    with pytest.raises(AgentSharedStateValidationError) as exc:
        repo.list_messages(limit=True)  # Boolean rejected
    assert str(exc.value) == ERROR_INVALID_LIMIT


# =============================================================================
# 6. Restart-Safe Reads
# =============================================================================

def test_restart_safe_reads_across_sessions(engine):
    """Committed shared state and messages survive session closure and restart."""
    SessionLocal = sessionmaker(bind=engine)

    sentinel_user_id = uuid.uuid4()
    sentinel_concept_id = uuid.uuid4()
    sentinel_job_id = uuid.uuid4()
    sentinel_msg_id = uuid.uuid4()

    # Session 1: Run work and commit
    with SessionLocal() as session1:
        u = User(id=sentinel_user_id)
        c = Concept(id=sentinel_concept_id, owner_id=sentinel_user_id, title="Restart Concept")
        j = AgentJob(
            id=sentinel_job_id,
            owner_id=sentinel_user_id,
            role="teacher",
            status="running",
            max_turns=5,
            max_requested_output_tokens=1000,
        )
        session1.add_all([u, c, j])
        session1.flush()

        repo1 = AgentSharedStateRepository(session1, sentinel_user_id)
        repo1.set_node_state(
            concept_id=sentinel_concept_id,
            job_id=sentinel_job_id,
            summary="Durable node observation",
            observation_type="recommendation",
        )
        repo1.send_message(
            sender_job_id=sentinel_job_id,
            sender_role="teacher",
            recipient_role="assessor",
            summary="Durable inter-agent communication",
            message_id=sentinel_msg_id,
        )
        session1.commit()

    # Session 2: Simulating application restart from clean engine
    with SessionLocal() as session2:
        repo2 = AgentSharedStateRepository(session2, sentinel_user_id)

        # State recovered
        state_recovered = repo2.get_node_state(sentinel_concept_id)
        assert state_recovered.summary == "Durable node observation"
        assert state_recovered.observation_type == "recommendation"
        assert state_recovered.version == 1

        # Message recovered
        msg_recovered = repo2.get_message(sentinel_msg_id)
        assert msg_recovered.summary == "Durable inter-agent communication"
        assert msg_recovered.status == "unread"

        # Cleanup test sentinel data
        session2.execute(text("DELETE FROM users WHERE id = :id"), {"id": sentinel_user_id})
        session2.commit()


# =============================================================================
# 7. Rollback / Caller-Owned Transactions
# =============================================================================

def test_caller_rollback_reverts_state_and_messages(db_session):
    """Caller rollback undoes repository operations; repository never commits."""
    user = create_user(db_session)
    concept = create_concept(db_session, user.id)
    job = create_agent_job(db_session, user.id)

    repo = AgentSharedStateRepository(db_session, user.id)

    repo.set_node_state(
        concept_id=concept.id,
        job_id=job.id,
        summary="Transient observation before rollback",
    )
    msg = repo.send_message(
        sender_job_id=job.id,
        sender_role="teacher",
        recipient_role="assessor",
        summary="Transient message before rollback",
    )
    msg_id = msg.id

    # Roll back caller transaction
    db_session.rollback()

    # Verify entities do not exist
    fresh_repo = AgentSharedStateRepository(db_session, user.id)
    with pytest.raises(AgentSharedStateNotFoundError):
        fresh_repo.get_node_state(concept.id)

    with pytest.raises(AgentMessageNotFoundError):
        fresh_repo.get_message(msg_id)


# =============================================================================
# 8. Legal Status, Role, and Recipient Validation
# =============================================================================

def test_invalid_role_rejected(db_session):
    """Invalid roles and sender role mismatch with AgentJob are rejected."""
    user = create_user(db_session)
    job = create_agent_job(db_session, user.id, role="teacher")
    repo = AgentSharedStateRepository(db_session, user.id)

    # Invalid role string
    with pytest.raises(AgentSharedStateValidationError) as exc:
        repo.send_message(
            sender_job_id=job.id,
            sender_role="admin",
            recipient_role="assessor",
            summary="Role test",
        )
    assert str(exc.value) == ERROR_INVALID_ROLE

    # Role mismatch with actual AgentJob role
    with pytest.raises(AgentSharedStateValidationError) as exc:
        repo.send_message(
            sender_job_id=job.id,
            sender_role="planner",  # Actual job role is teacher
            recipient_role="assessor",
            summary="Role test",
        )
    assert str(exc.value) == ERROR_INVALID_ROLE


def test_message_without_recipient_rejected(db_session):
    """Message specifying neither recipient_role nor recipient_job_id is rejected."""
    user = create_user(db_session)
    job = create_agent_job(db_session, user.id, role="teacher")
    repo = AgentSharedStateRepository(db_session, user.id)

    with pytest.raises(AgentSharedStateValidationError) as exc:
        repo.send_message(
            sender_job_id=job.id,
            sender_role="teacher",
            summary="Missing recipient",
        )
    assert str(exc.value) == ERROR_INVALID_RECIPIENT


def test_invalid_message_status_rejected(db_session):
    """Updating message status to an invalid status value is rejected."""
    user = create_user(db_session)
    job = create_agent_job(db_session, user.id, role="teacher")
    repo = AgentSharedStateRepository(db_session, user.id)

    msg = repo.send_message(
        sender_job_id=job.id,
        sender_role="teacher",
        recipient_role="assessor",
        summary="Status test",
    )

    with pytest.raises(AgentSharedStateValidationError) as exc:
        repo.update_message_status(msg.id, "invalid_status")
    assert str(exc.value) == ERROR_INVALID_STATUS


def test_invalid_observation_type_rejected(db_session):
    """Setting node state with invalid observation_type is rejected."""
    user = create_user(db_session)
    concept = create_concept(db_session, user.id)
    job = create_agent_job(db_session, user.id)
    repo = AgentSharedStateRepository(db_session, user.id)

    with pytest.raises(AgentSharedStateValidationError) as exc:
        repo.set_node_state(
            concept_id=concept.id,
            job_id=job.id,
            summary="Observation test",
            observation_type="unsupported_type",
        )
    assert str(exc.value) == ERROR_INVALID_OBSERVATION_TYPE


# =============================================================================
# 9. Fixed Redacted Errors with Hostile Datetime / Metadata Handling
# =============================================================================

def test_redacted_errors_hostile_canary_not_reflected(db_session):
    """Hostile canary strings are never reflected in error messages or representations."""
    user = create_user(db_session)
    repo = AgentSharedStateRepository(db_session, user.id)

    canary = "SECRET_CANARY_LEAK_TOKEN_98765"

    with pytest.raises(AgentSharedStateValidationError) as exc:
        repo.get_node_state(canary)
    assert canary not in str(exc.value)
    assert canary not in repr(exc.value)

    with pytest.raises(AgentSharedStateValidationError) as exc:
        repo.get_message(canary)
    assert canary not in str(exc.value)
    assert canary not in repr(exc.value)


def test_redacted_errors_hostile_tzinfo_callback(db_session):
    """Hostile custom tzinfo raising sensitive exception is caught and redacted."""
    user = create_user(db_session)
    concept = create_concept(db_session, user.id)
    job = create_agent_job(db_session, user.id)
    repo = AgentSharedStateRepository(db_session, user.id)

    class HostileTz(tzinfo):
        def utcoffset(self, dt):
            raise RuntimeError("CRITICAL_DATABASE_SECRET_LEAK_12345")

        def dst(self, dt):
            return timedelta(0)

        def tzname(self, dt):
            return "Hostile"

    hostile_dt = datetime(2026, 11, 23, 12, 0, tzinfo=HostileTz())

    with pytest.raises(AgentSharedStateValidationError) as exc:
        repo.set_node_state(
            concept_id=concept.id,
            job_id=job.id,
            summary="Hostile tz test",
            created_at=hostile_dt,
        )

    assert str(exc.value) == ERROR_INVALID_TIMESTAMP
    assert "CRITICAL_DATABASE_SECRET_LEAK_12345" not in str(exc.value)
    assert exc.value.__cause__ is None


def test_metadata_security_rejects_forbidden_keys(db_session):
    """Metadata/payload keys with prompts, tokens, secrets, or learner blobs are rejected."""
    user = create_user(db_session)
    concept = create_concept(db_session, user.id)
    job = create_agent_job(db_session, user.id)
    repo = AgentSharedStateRepository(db_session, user.id)

    forbidden_keys = [
        "prompt",
        "system_prompt",
        "user_prompt",
        "api_key",
        "bearer_token",
        "secret",
        "credentials",
        "raw_error",
        "traceback",
        "learner_payload",
        "learner_state",
        "learner_blob",
        "raw_provider_output",
        "auth_token",
    ]

    for fkey in forbidden_keys:
        with pytest.raises(AgentSharedStateValidationError) as exc:
            repo.set_node_state(
                concept_id=concept.id,
                job_id=job.id,
                summary="Valid summary",
                metadata={fkey: "test_val"},
            )
        assert str(exc.value) == ERROR_FORBIDDEN_CONTENT


def test_metadata_security_rejects_credentials_and_tracebacks(db_session):
    """Bearer tokens, JWTs, PEM keys, and tracebacks in payloads/metadata are rejected."""
    user = create_user(db_session)
    concept = create_concept(db_session, user.id)
    job = create_agent_job(db_session, user.id)
    repo = AgentSharedStateRepository(db_session, user.id)

    hostile_values = [
        "Bearer secret_bearer_token_abc123",
        "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0",
        "-----BEGIN RSA PRIVATE KEY-----",
        "Traceback (most recent call last):",
    ]

    for hval in hostile_values:
        with pytest.raises(AgentSharedStateValidationError) as exc:
            repo.send_message(
                sender_job_id=job.id,
                sender_role="teacher",
                recipient_role="assessor",
                summary="Valid summary",
                payload={"info": hval},
            )
        assert str(exc.value) == ERROR_FORBIDDEN_CONTENT


def test_pre_sql_type_checks_reject_booleans(db_session):
    """Bools must be rejected where UUIDs, strings, ints, or dicts are expected."""
    user = create_user(db_session)
    concept = create_concept(db_session, user.id)
    job = create_agent_job(db_session, user.id)
    repo = AgentSharedStateRepository(db_session, user.id)

    # Boolean concept_id
    with pytest.raises(AgentSharedStateValidationError) as exc:
        repo.set_node_state(concept_id=True, job_id=job.id, summary="Valid")
    assert str(exc.value) == ERROR_INVALID_CONCEPT_ID

    # Boolean job_id
    with pytest.raises(AgentSharedStateValidationError) as exc:
        repo.set_node_state(concept_id=concept.id, job_id=True, summary="Valid")
    assert str(exc.value) == ERROR_INVALID_JOB_ID

    # Boolean summary
    with pytest.raises(AgentSharedStateValidationError) as exc:
        repo.set_node_state(concept_id=concept.id, job_id=job.id, summary=True)
    assert str(exc.value) == ERROR_INVALID_SUMMARY

    # Boolean expected_version
    with pytest.raises(AgentSharedStateValidationError) as exc:
        repo.set_node_state(concept_id=concept.id, job_id=job.id, summary="Valid", expected_version=True)
    assert str(exc.value) == ERROR_INVALID_VERSION


# =============================================================================
# 10. Migration Roundtrip & Schema Integrity
# =============================================================================

def test_migration_schema_tables_and_indexes_exist(engine):
    """Verify table, columns, and indexes created by migration 20261123_0008."""
    inspector = inspect(engine)
    tables = set(inspector.get_table_names())

    assert "agent_shared_states" in tables
    assert "agent_messages" in tables

    # Columns of agent_shared_states
    state_cols = {c["name"]: c for c in inspector.get_columns("agent_shared_states")}
    expected_state_cols = {
        "id",
        "owner_id",
        "concept_id",
        "job_id",
        "state_key",
        "version",
        "observation_type",
        "summary",
        "state_reference",
        "metadata",
        "history",
        "created_at",
        "updated_at",
    }
    assert expected_state_cols.issubset(set(state_cols.keys()))
    assert state_cols["created_at"]["type"].timezone is True
    assert state_cols["updated_at"]["type"].timezone is True

    # Columns of agent_messages
    msg_cols = {c["name"]: c for c in inspector.get_columns("agent_messages")}
    expected_msg_cols = {
        "id",
        "owner_id",
        "sender_job_id",
        "sender_role",
        "recipient_role",
        "recipient_job_id",
        "concept_id",
        "state_id",
        "message_type",
        "status",
        "summary",
        "payload",
        "metadata",
        "created_at",
        "updated_at",
    }
    assert expected_msg_cols.issubset(set(msg_cols.keys()))
    assert msg_cols["created_at"]["type"].timezone is True
    assert msg_cols["updated_at"]["type"].timezone is True

    # Indexes on agent_shared_states
    state_indexes = {ix["name"] for ix in inspector.get_indexes("agent_shared_states")}
    assert "ix_agent_shared_states_owner_id" in state_indexes
    assert "ix_agent_shared_states_owner_concept" in state_indexes
    assert "ix_agent_shared_states_owner_job" in state_indexes
    assert "ix_agent_shared_states_owner_updated_at" in state_indexes

    # Indexes on agent_messages
    msg_indexes = {ix["name"] for ix in inspector.get_indexes("agent_messages")}
    assert "ix_agent_messages_owner_id" in msg_indexes
    assert "ix_agent_messages_owner_recipient_role" in msg_indexes
    assert "ix_agent_messages_owner_recipient_job" in msg_indexes
    assert "ix_agent_messages_owner_sender_job" in msg_indexes
    assert "ix_agent_messages_owner_status" in msg_indexes
    assert "ix_agent_messages_owner_concept_id" in msg_indexes
    assert "ix_agent_messages_owner_created_at" in msg_indexes


def test_migration_roundtrip_downgrade_and_upgrade(engine):
    """Test Alembic downgrade to 20261123_0007 and re-upgrade to head."""
    # 1. Downgrade to 20261123_0007
    subprocess.run(
        ["alembic", "downgrade", "20261123_0007"],
        check=True,
        timeout=30,
        capture_output=True,
        text=True,
    )

    try:
        inspector = inspect(engine)
        tables = set(inspector.get_table_names())
        assert "agent_shared_states" not in tables
        assert "agent_messages" not in tables
        # Prior tables preserved
        assert "artifacts" in tables
        assert "agent_jobs" in tables
        assert "concepts" in tables

        # 2. Re-upgrade to head (20261123_0008)
        subprocess.run(
            ["alembic", "upgrade", "head"],
            check=True,
            timeout=30,
            capture_output=True,
            text=True,
        )

        inspector_after = inspect(engine)
        tables_after = set(inspector_after.get_table_names())
        assert "agent_shared_states" in tables_after
        assert "agent_messages" in tables_after
    finally:
        # Guarantee head upgrade on test exit
        subprocess.run(
            ["alembic", "upgrade", "head"],
            check=True,
            timeout=30,
            capture_output=True,
            text=True,
        )
