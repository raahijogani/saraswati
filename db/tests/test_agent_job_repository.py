"""PostgreSQL integration tests for AgentJobRepository and persistence foundation."""

import copy
from dataclasses import FrozenInstanceError
from datetime import datetime, timedelta, timezone
from unittest.mock import patch
import uuid
import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from saraswati_db.agent_job_repository import (
    AgentJobBudgetExhaustedError,
    AgentJobNotFoundError,
    AgentJobRepository,
    AgentJobRepositoryError,
    AgentJobSnapshot,
    AgentJobStateError,
    AgentJobStatus,
    AgentJobValidationError,
    AgentRole,
    LEGAL_TRANSITIONS,
    TERMINAL_STATUSES,
    VALID_ROLES,
    VALID_STATUSES,
)
from saraswati_db.models import AgentJob, User


def create_user(db_session) -> User:
    """Helper to create a user in the test database."""
    user = User(id=uuid.uuid4())
    db_session.add(user)
    db_session.flush()
    return user


# =============================================================================
# 1. Basic CRUD, Creation Defaults, and Projection Immutability
# =============================================================================

def test_create_job_defaults_and_projection(db_session):
    """Test job creation assigns expected defaults and returns immutable projection."""
    user = create_user(db_session)
    repo = AgentJobRepository(db_session, user.id)

    job_id = uuid.uuid4()
    snapshot = repo.create(
        role="planner",
        max_turns=10,
        max_requested_output_tokens=2048,
        job_id=job_id,
    )

    assert snapshot.id == job_id
    assert snapshot.owner_id == user.id
    assert snapshot.role == "planner"
    assert snapshot.status == "queued"
    assert snapshot.max_turns == 10
    assert snapshot.max_requested_output_tokens == 2048
    assert snapshot.turns_reserved == 0
    assert snapshot.requested_output_tokens_reserved == 0
    assert snapshot.remaining_turns == 10
    assert snapshot.remaining_requested_output_tokens == 2048
    assert snapshot.cancel_requested is False
    assert snapshot.result_metadata is None
    assert snapshot.result is None
    assert snapshot.error_code is None
    assert snapshot.started_at is None
    assert snapshot.finished_at is None
    assert isinstance(snapshot.created_at, datetime)
    assert isinstance(snapshot.updated_at, datetime)

    # Immutability: frozen dataclass cannot be modified
    with pytest.raises((FrozenInstanceError, AttributeError)):
        snapshot.status = "running"  # type: ignore[misc]

    # Retrieval through get
    fetched = repo.get(job_id)
    assert fetched.id == job_id
    assert fetched.status == "queued"
    assert fetched.role == "planner"


def test_create_with_enum_and_string_role(db_session):
    """Verify create accepts both string and AgentRole enum values."""
    user = create_user(db_session)
    repo = AgentJobRepository(db_session, user.id)

    for role in (AgentRole.PLANNER, AgentRole.PROBER, AgentRole.TEACHER, AgentRole.ASSESSOR):
        snap_enum = repo.create(
            role=role,
            max_turns=5,
            max_requested_output_tokens=1000,
        )
        assert snap_enum.role == role.value

        snap_str = repo.create(
            role=role.value,
            max_turns=5,
            max_requested_output_tokens=1000,
        )
        assert snap_str.role == role.value


def test_projection_deepcopy_isolation(db_session):
    """Ensure mutating nested result_metadata from snapshot does not alter repo state."""
    user = create_user(db_session)
    repo = AgentJobRepository(db_session, user.id)

    job = repo.create(role="planner", max_turns=5, max_requested_output_tokens=1000)
    repo.update(job.id, status="running")
    meta = {"turns_used": 3, "finish_reason": "stop"}
    completed = repo.update(job.id, status="completed", result_metadata=meta)

    # Mutate retrieved metadata dictionary
    retrieved_meta = completed.result_metadata
    assert retrieved_meta is not None
    retrieved_meta["turns_used"] = 999
    retrieved_meta["extra"] = "injected"

    # Fetch again from repo; verify persisted data remains untouched
    fresh = repo.get(job.id)
    assert fresh.result_metadata == {"turns_used": 3, "finish_reason": "stop"}


# =============================================================================
# 2. Owner Isolation & Cascade Delete
# =============================================================================

def test_owner_isolation_get_list_cancel_update(db_session):
    """Verify strict owner isolation: foreign jobs are indistinguishable from missing."""
    user_a = create_user(db_session)
    user_b = create_user(db_session)

    repo_a = AgentJobRepository(db_session, user_a.id)
    repo_b = AgentJobRepository(db_session, user_b.id)

    job_a = repo_a.create(role="teacher", max_turns=5, max_requested_output_tokens=1000)

    # User B cannot get User A's job
    with pytest.raises(AgentJobNotFoundError):
        repo_b.get(job_a.id)

    # User B's list does not include User A's job
    b_jobs = repo_b.list()
    assert all(j.id != job_a.id for j in b_jobs)

    # User B cannot cancel User A's job
    with pytest.raises(AgentJobNotFoundError):
        repo_b.cancel(job_a.id)

    # User B cannot update User A's job
    with pytest.raises(AgentJobNotFoundError):
        repo_b.update(job_a.id, status="running")

    # User B cannot reserve turns on User A's job
    with pytest.raises(AgentJobNotFoundError):
        repo_b.reserve_turn(job_a.id, max_tokens=100)


def test_foreign_key_cascade_delete(db_session):
    """Verify deleting a user cascades to delete their agent jobs."""
    user = create_user(db_session)
    repo = AgentJobRepository(db_session, user.id)

    job = repo.create(role="prober", max_turns=5, max_requested_output_tokens=1000)
    job_id = job.id

    # Delete the user
    db_session.delete(user)
    db_session.flush()

    # Verify agent job row was cascade-deleted in PostgreSQL
    raw_row = db_session.execute(
        text("SELECT id FROM agent_jobs WHERE id = :jid"), {"jid": job_id}
    ).fetchone()
    assert raw_row is None


# =============================================================================
# 3. Valid Lifecycle Transitions
# =============================================================================

def test_lifecycle_queued_to_running_to_completed(db_session):
    """Test standard successful job flow: queued -> running -> completed."""
    user = create_user(db_session)
    repo = AgentJobRepository(db_session, user.id)

    job = repo.create(role="planner", max_turns=5, max_requested_output_tokens=2000)
    assert job.status == "queued"
    assert job.started_at is None
    assert job.finished_at is None

    # Transition: queued -> running
    running = repo.update(job.id, status="running")
    assert running.status == "running"
    assert running.started_at is not None
    assert running.finished_at is None

    # Transition: running -> completed
    meta = {"output_tokens_used": 850, "finish_reason": "stop"}
    completed = repo.update(job.id, status="completed", result_metadata=meta)
    assert completed.status == "completed"
    assert completed.started_at == running.started_at
    assert completed.finished_at is not None
    assert completed.finished_at >= completed.started_at
    assert completed.result_metadata == meta
    assert completed.error_code is None


def test_lifecycle_queued_to_cancelled(db_session):
    """Test cancelling a queued job directly."""
    user = create_user(db_session)
    repo = AgentJobRepository(db_session, user.id)

    job = repo.create(role="teacher", max_turns=5, max_requested_output_tokens=1000)
    cancelled = repo.cancel(job.id)

    assert cancelled.status == "cancelled"
    assert cancelled.cancel_requested is True
    assert cancelled.started_at is None
    assert cancelled.finished_at is not None


def test_lifecycle_running_to_failed(db_session):
    """Test failing a running job with a sanitized error code."""
    user = create_user(db_session)
    repo = AgentJobRepository(db_session, user.id)

    job = repo.create(role="assessor", max_turns=3, max_requested_output_tokens=1000)
    repo.update(job.id, status="running")

    failed = repo.update(
        job.id,
        status="failed",
        error_code="deadline_exceeded",
        result_metadata={"step": 2},
    )
    assert failed.status == "failed"
    assert failed.error_code == "deadline_exceeded"
    assert failed.result_metadata == {"step": 2}
    assert failed.finished_at is not None
    assert failed.started_at is not None
    assert failed.finished_at >= failed.started_at


def test_lifecycle_running_to_cancelled(db_session):
    """Test cancelling a running job."""
    user = create_user(db_session)
    repo = AgentJobRepository(db_session, user.id)

    job = repo.create(role="planner", max_turns=5, max_requested_output_tokens=1000)
    repo.update(job.id, status="running")

    cancelled = repo.cancel(job.id)
    assert cancelled.status == "cancelled"
    assert cancelled.cancel_requested is True
    assert cancelled.started_at is not None
    assert cancelled.finished_at is not None
    assert cancelled.finished_at >= cancelled.started_at


# =============================================================================
# 4. Invalid Lifecycle Transitions & State Errors
# =============================================================================

@pytest.mark.parametrize(
    "initial_status,target_status",
    [
        ("queued", "completed"),
        ("queued", "failed"),
        ("completed", "running"),
        ("completed", "queued"),
        ("completed", "failed"),
        ("completed", "cancelled"),
        ("failed", "running"),
        ("failed", "queued"),
        ("failed", "completed"),
        ("failed", "cancelled"),
        ("cancelled", "running"),
        ("cancelled", "queued"),
        ("cancelled", "completed"),
        ("cancelled", "failed"),
    ],
)
def test_illegal_state_transitions_rejected(db_session, initial_status, target_status):
    """Verify illegal transitions are rejected with AgentJobStateError."""
    user = create_user(db_session)
    repo = AgentJobRepository(db_session, user.id)

    job = repo.create(role="planner", max_turns=5, max_requested_output_tokens=1000)

    # Bring job to initial_status
    if initial_status == "running":
        repo.update(job.id, status="running")
    elif initial_status == "completed":
        repo.update(job.id, status="running")
        repo.update(job.id, status="completed")
    elif initial_status == "failed":
        repo.update(job.id, status="running")
        repo.update(job.id, status="failed", error_code="internal_error")
    elif initial_status == "cancelled":
        repo.cancel(job.id)

    # Attempt illegal transition
    with pytest.raises(AgentJobStateError):
        repo.update(job.id, status=target_status, error_code="err" if target_status == "failed" else None)


def test_completed_job_requires_no_error_code(db_session):
    """Completed jobs cannot have an error_code."""
    user = create_user(db_session)
    repo = AgentJobRepository(db_session, user.id)

    job = repo.create(role="planner", max_turns=5, max_requested_output_tokens=1000)
    repo.update(job.id, status="running")

    with pytest.raises(AgentJobValidationError):
        repo.update(job.id, status="completed", error_code="unexpected_error")


def test_failed_job_requires_error_code(db_session):
    """Failed jobs require an error_code."""
    user = create_user(db_session)
    repo = AgentJobRepository(db_session, user.id)

    job = repo.create(role="planner", max_turns=5, max_requested_output_tokens=1000)
    repo.update(job.id, status="running")

    with pytest.raises(AgentJobValidationError):
        repo.update(job.id, status="failed", error_code=None)


# =============================================================================
# 5. Cancellation Idempotence
# =============================================================================

def test_cancellation_idempotence_queued_job(db_session):
    """Calling cancel repeatedly on a queued job is idempotent."""
    user = create_user(db_session)
    repo = AgentJobRepository(db_session, user.id)

    job = repo.create(role="prober", max_turns=5, max_requested_output_tokens=1000)

    first_cancel = repo.cancel(job.id)
    assert first_cancel.status == "cancelled"
    assert first_cancel.cancel_requested is True

    second_cancel = repo.cancel(job.id)
    assert second_cancel.status == "cancelled"
    assert second_cancel.cancel_requested is True
    assert second_cancel.finished_at == first_cancel.finished_at


def test_cancellation_idempotence_running_job(db_session):
    """Calling cancel repeatedly on a running job is idempotent."""
    user = create_user(db_session)
    repo = AgentJobRepository(db_session, user.id)

    job = repo.create(role="teacher", max_turns=5, max_requested_output_tokens=1000)
    repo.update(job.id, status="running")

    first_cancel = repo.cancel(job.id)
    assert first_cancel.status == "cancelled"

    second_cancel = repo.cancel(job.id)
    assert second_cancel.status == "cancelled"
    assert second_cancel.finished_at == first_cancel.finished_at


def test_cancel_terminal_job_raises_state_error(db_session):
    """Attempting to cancel an already completed or failed job raises AgentJobStateError."""
    user = create_user(db_session)
    repo = AgentJobRepository(db_session, user.id)

    # Completed job
    job1 = repo.create(role="assessor", max_turns=5, max_requested_output_tokens=1000)
    repo.update(job1.id, status="running")
    repo.update(job1.id, status="completed")

    with pytest.raises(AgentJobStateError):
        repo.cancel(job1.id)

    # Failed job
    job2 = repo.create(role="assessor", max_turns=5, max_requested_output_tokens=1000)
    repo.update(job2.id, status="running")
    repo.update(job2.id, status="failed", error_code="turn_budget_exhausted")

    with pytest.raises(AgentJobStateError):
        repo.cancel(job2.id)


# =============================================================================
# 6. Pre-SQL Validation & Bounds Checking
# =============================================================================

@pytest.mark.parametrize("invalid_role", ["", "admin", "unknown", 123, True, None, "PLANNER"])
def test_invalid_role_rejected(db_session, invalid_role):
    """Verify invalid roles are rejected before SQL."""
    user = create_user(db_session)
    repo = AgentJobRepository(db_session, user.id)

    with pytest.raises(AgentJobValidationError):
        repo.create(role=invalid_role, max_turns=5, max_requested_output_tokens=1000)


@pytest.mark.parametrize("invalid_turns", [0, -1, -100, 10001, True, False, 1.5, "10", None])
def test_invalid_max_turns_rejected(db_session, invalid_turns):
    """Verify max_turns must be an exact positive integer within bounds."""
    user = create_user(db_session)
    repo = AgentJobRepository(db_session, user.id)

    with pytest.raises(AgentJobValidationError):
        repo.create(role="planner", max_turns=invalid_turns, max_requested_output_tokens=1000)


@pytest.mark.parametrize("invalid_tokens", [0, -1, -500, 10000001, True, False, 100.5, "1000", None])
def test_invalid_max_requested_output_tokens_rejected(db_session, invalid_tokens):
    """Verify max_requested_output_tokens must be an exact positive integer within bounds."""
    user = create_user(db_session)
    repo = AgentJobRepository(db_session, user.id)

    with pytest.raises(AgentJobValidationError):
        repo.create(role="planner", max_turns=5, max_requested_output_tokens=invalid_tokens)


@pytest.mark.parametrize("invalid_reserved", [-1, 6, True, "0", None])
def test_invalid_turns_reserved_rejected(db_session, invalid_reserved):
    """Verify turns_reserved must be an exact non-negative int <= max_turns."""
    user = create_user(db_session)
    repo = AgentJobRepository(db_session, user.id)

    with pytest.raises(AgentJobValidationError):
        repo.create(
            role="planner",
            max_turns=5,
            max_requested_output_tokens=1000,
            turns_reserved=invalid_reserved,
        )


def test_decreasing_reservations_rejected(db_session):
    """Reservation counters cannot decrease."""
    user = create_user(db_session)
    repo = AgentJobRepository(db_session, user.id)

    job = repo.create(
        role="planner",
        max_turns=10,
        max_requested_output_tokens=2000,
        turns_reserved=3,
        requested_output_tokens_reserved=500,
    )
    repo.update(job.id, status="running")

    with pytest.raises(AgentJobValidationError, match="turns_reserved cannot decrease"):
        repo.update(job.id, turns_reserved=2)

    with pytest.raises(AgentJobValidationError, match="requested_output_tokens_reserved cannot decrease"):
        repo.update(job.id, requested_output_tokens_reserved=400)


def test_cannot_unrequest_cancellation(db_session):
    """cancel_requested flag cannot be toggled back to False."""
    user = create_user(db_session)
    repo = AgentJobRepository(db_session, user.id)

    job = repo.create(role="planner", max_turns=5, max_requested_output_tokens=1000)
    repo.update(job.id, status="running", cancel_requested=True)

    with pytest.raises(AgentJobValidationError, match="cancel_requested cannot be reset to false"):
        repo.update(job.id, cancel_requested=False)


@pytest.mark.parametrize("invalid_uuid", ["not-a-uuid", 12345, True, ""])
def test_invalid_uuid_rejected(db_session, invalid_uuid):
    """UUID fields must be valid UUID instances or strings."""
    user = create_user(db_session)
    repo = AgentJobRepository(db_session, user.id)

    with pytest.raises(AgentJobValidationError):
        repo.get(invalid_uuid)

    with pytest.raises(AgentJobValidationError):
        repo.create(role="planner", max_turns=5, max_requested_output_tokens=1000, job_id=invalid_uuid)


@pytest.mark.parametrize("invalid_limit", [0, -1, 501, True, False, 50.5, "50"])
def test_invalid_list_limit_rejected(db_session, invalid_limit):
    """Pagination limit must be an exact integer between 1 and 500."""
    user = create_user(db_session)
    repo = AgentJobRepository(db_session, user.id)

    with pytest.raises(AgentJobValidationError):
        repo.list(limit=invalid_limit)


# =============================================================================
# 7. List and Keyset Pagination
# =============================================================================

def test_list_filtering_and_keyset_pagination(db_session):
    """Test listing with role, status filters and deterministic keyset pagination."""
    user = create_user(db_session)
    repo = AgentJobRepository(db_session, user.id)

    jobs = [
        repo.create(role="planner", max_turns=5, max_requested_output_tokens=1000),
        repo.create(role="teacher", max_turns=5, max_requested_output_tokens=1000),
        repo.create(role="planner", max_turns=5, max_requested_output_tokens=1000),
        repo.create(role="assessor", max_turns=5, max_requested_output_tokens=1000),
    ]
    repo.update(jobs[1].id, status="running")

    # Filter by role
    planners = repo.list(role="planner")
    assert len(planners) == 2
    assert all(j.role == "planner" for j in planners)

    # Filter by status
    running = repo.list(status="running")
    assert len(running) == 1
    assert running[0].id == jobs[1].id

    # Keyset pagination with limit and after_id
    sorted_ids = sorted(j.id for j in jobs)
    page1 = repo.list(limit=2)
    assert len(page1) == 2
    assert page1[0].id == sorted_ids[0]
    assert page1[1].id == sorted_ids[1]

    page2 = repo.list(limit=2, after_id=page1[1].id)
    assert len(page2) == 2
    assert page2[0].id == sorted_ids[2]
    assert page2[1].id == sorted_ids[3]


# =============================================================================
# 8. Secret, Prompt, Raw-Error & Learner Blob Rejection
# =============================================================================

@pytest.mark.parametrize(
    "forbidden_key",
    [
        "prompt",
        "system_prompt",
        "user_prompt",
        "bearer_token",
        "session_token",
        "auth_token",
        "access_token",
        "api_key",
        "client_secret",
        "password",
        "credentials",
        "raw_error",
        "traceback",
        "stack_trace",
        "learner_payload",
        "learner_state",
        "learner_blob",
    ],
)
def test_forbidden_metadata_keys_rejected(db_session, forbidden_key):
    """Verify result_metadata rejects secret, prompt, raw error, or learner blob keys."""
    user = create_user(db_session)
    repo = AgentJobRepository(db_session, user.id)

    job = repo.create(role="planner", max_turns=5, max_requested_output_tokens=1000)
    repo.update(job.id, status="running")

    with pytest.raises(AgentJobValidationError, match="Forbidden metadata key"):
        repo.update(
            job.id,
            status="completed",
            result_metadata={forbidden_key: "some_value"},
        )


@pytest.mark.parametrize(
    "leaked_value",
    [
        "Bearer eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.doNotLeakThis",
        "Traceback (most recent call last):\n  File 'runner.py', line 12",
        "-----BEGIN RSA PRIVATE KEY-----\nMIIEowIBAAKCAQEA...",
    ],
)
def test_forbidden_metadata_values_rejected(db_session, leaked_value):
    """Verify result_metadata rejects secret patterns or tracebacks in values."""
    user = create_user(db_session)
    repo = AgentJobRepository(db_session, user.id)

    job = repo.create(role="planner", max_turns=5, max_requested_output_tokens=1000)
    repo.update(job.id, status="running")

    with pytest.raises(AgentJobValidationError):
        repo.update(
            job.id,
            status="completed",
            result_metadata={"notes": leaked_value},
        )


@pytest.mark.parametrize(
    "invalid_error_code",
    [
        "Internal Server Error: failed to connect",  # spaces
        "error\ncode",                                # newline
        "Error_Code",                                 # uppercase
        "error<script>",                              # special characters
        "a" * 65,                                     # length > 64
        "",                                           # empty
    ],
)
def test_invalid_error_code_rejected(db_session, invalid_error_code):
    """Error codes must be sanitized lowercase tokens without spaces or raw traces."""
    user = create_user(db_session)
    repo = AgentJobRepository(db_session, user.id)

    job = repo.create(role="planner", max_turns=5, max_requested_output_tokens=1000)
    repo.update(job.id, status="running")

    with pytest.raises(AgentJobValidationError):
        repo.update(job.id, status="failed", error_code=invalid_error_code)


@pytest.mark.parametrize(
    "disallowed_kwarg",
    [
        {"prompt": "What is 2+2?"},
        {"bearer_token": "secret"},
        {"credentials": {}},
        {"raw_error": "boom"},
        {"learner_payload": {}},
    ],
)
def test_disallowed_kwargs_rejected_on_create_and_update(db_session, disallowed_kwarg):
    """Repository methods reject secret, prompt, or arbitrary kwargs."""
    user = create_user(db_session)
    repo = AgentJobRepository(db_session, user.id)

    with pytest.raises(AgentJobValidationError, match="Unexpected or disallowed arguments"):
        repo.create(role="planner", max_turns=5, max_requested_output_tokens=1000, **disallowed_kwarg)

    job = repo.create(role="planner", max_turns=5, max_requested_output_tokens=1000)
    with pytest.raises(AgentJobValidationError, match="Unexpected or disallowed arguments"):
        repo.update(job.id, **disallowed_kwarg)


# =============================================================================
# 9. Caller-Transaction Contract & Rollback Behavior
# =============================================================================

def test_repo_never_commits_rolls_back_or_closes(db_session):
    """The repository must never call commit, rollback, or close on the caller's session."""
    user = create_user(db_session)
    repo = AgentJobRepository(db_session, user.id)

    with patch.object(db_session, "commit") as mock_commit, \
         patch.object(db_session, "rollback") as mock_rollback, \
         patch.object(db_session, "close") as mock_close:

        job = repo.create(role="planner", max_turns=5, max_requested_output_tokens=1000)
        repo.get(job.id)
        repo.list()
        repo.update(job.id, status="running")
        repo.reserve_turn(job.id, max_tokens=100)
        repo.cancel(job.id)

        assert mock_commit.call_count == 0
        assert mock_rollback.call_count == 0
        assert mock_close.call_count == 0


def test_caller_rollback_discards_uncommitted_job(db_session):
    """Caller session rollback successfully rolls back repository operations."""
    user = create_user(db_session)
    repo = AgentJobRepository(db_session, user.id)

    job = repo.create(role="planner", max_turns=5, max_requested_output_tokens=1000)
    job_id = job.id

    # Roll back transaction
    db_session.rollback()

    # Verify job does not exist in DB
    with pytest.raises(AgentJobNotFoundError):
        repo.get(job_id)


# =============================================================================
# 10. Sequential Turn Reservation Helper
# =============================================================================

def test_reserve_turn_success_and_exhaustion(db_session):
    """Test reserve_turn bounds logical model calls and requested tokens."""
    user = create_user(db_session)
    repo = AgentJobRepository(db_session, user.id)

    job = repo.create(role="planner", max_turns=2, max_requested_output_tokens=500)
    repo.update(job.id, status="running")

    # Reserve turn 1
    t1 = repo.reserve_turn(job.id, max_tokens=250)
    assert t1.turns_reserved == 1
    assert t1.requested_output_tokens_reserved == 250
    assert t1.remaining_turns == 1
    assert t1.remaining_requested_output_tokens == 250

    # Reserve turn 2
    t2 = repo.reserve_turn(job.id, max_tokens=200)
    assert t2.turns_reserved == 2
    assert t2.requested_output_tokens_reserved == 450
    assert t2.remaining_turns == 0
    assert t2.remaining_requested_output_tokens == 50

    # Turn budget exhausted (turns_reserved + 1 > max_turns)
    with pytest.raises(AgentJobBudgetExhaustedError, match="Agent turn budget exhausted"):
        repo.reserve_turn(job.id, max_tokens=10)


def test_reserve_turn_token_budget_exhaustion(db_session):
    """Test token budget exhaustion when turns remain."""
    user = create_user(db_session)
    repo = AgentJobRepository(db_session, user.id)

    job = repo.create(role="prober", max_turns=5, max_requested_output_tokens=300)
    repo.update(job.id, status="running")

    # First turn uses 250 tokens
    repo.reserve_turn(job.id, max_tokens=250)

    # Second turn attempts to use 100 tokens (> 50 remaining)
    with pytest.raises(AgentJobBudgetExhaustedError, match="Agent turn budget exhausted"):
        repo.reserve_turn(job.id, max_tokens=100)


def test_reserve_turn_invalid_states(db_session):
    """reserve_turn rejects non-running or cancel_requested jobs."""
    user = create_user(db_session)
    repo = AgentJobRepository(db_session, user.id)

    job = repo.create(role="teacher", max_turns=5, max_requested_output_tokens=1000)

    # Cannot reserve on queued job
    with pytest.raises(AgentJobStateError, match="Cannot reserve turn on job with status 'queued'"):
        repo.reserve_turn(job.id, max_tokens=100)

    # Move to running with cancel_requested
    repo.update(job.id, status="running", cancel_requested=True)
    with pytest.raises(AgentJobStateError, match="Cannot reserve turn on job with cancel_requested=True"):
        repo.reserve_turn(job.id, max_tokens=100)


# =============================================================================
# 11. Direct PostgreSQL Constraint Integrity Checks
# =============================================================================

def test_sql_check_constraint_role(db_session):
    """Verify PostgreSQL check constraint rejects invalid role directly."""
    user = create_user(db_session)
    job = AgentJob(
        owner_id=user.id,
        role="invalid_role",
        status="queued",
        max_turns=5,
        max_requested_output_tokens=1000,
    )
    db_session.add(job)
    with pytest.raises(IntegrityError):
        db_session.flush()
    db_session.rollback()


def test_sql_check_constraint_status(db_session):
    """Verify PostgreSQL check constraint rejects invalid status directly."""
    user = create_user(db_session)
    job = AgentJob(
        owner_id=user.id,
        role="planner",
        status="invalid_status",
        max_turns=5,
        max_requested_output_tokens=1000,
    )
    db_session.add(job)
    with pytest.raises(IntegrityError):
        db_session.flush()
    db_session.rollback()


def test_sql_check_constraint_timestamp_order(db_session):
    """Verify PostgreSQL check constraint rejects finished_at earlier than started_at."""
    user = create_user(db_session)
    now = datetime.now(timezone.utc)
    job = AgentJob(
        owner_id=user.id,
        role="planner",
        status="completed",
        max_turns=5,
        max_requested_output_tokens=1000,
        started_at=now,
        finished_at=now - timedelta(seconds=10),
    )
    db_session.add(job)
    with pytest.raises(IntegrityError):
        db_session.flush()
    db_session.rollback()


def test_sql_check_constraint_bounds(db_session):
    """Verify PostgreSQL check constraint rejects negative or out-of-range bounds."""
    user = create_user(db_session)
    job = AgentJob(
        owner_id=user.id,
        role="planner",
        status="queued",
        max_turns=0,  # Invalid: must be >= 1
        max_requested_output_tokens=1000,
    )
    db_session.add(job)
    with pytest.raises(IntegrityError):
        db_session.flush()
    db_session.rollback()


def test_sql_check_constraint_result_metadata_not_array(db_session):
    """Verify PostgreSQL check constraint rejects non-object (e.g. array) metadata."""
    user = create_user(db_session)
    now = datetime.now(timezone.utc)
    job = AgentJob(
        owner_id=user.id,
        role="planner",
        status="completed",
        max_turns=5,
        max_requested_output_tokens=1000,
        started_at=now,
        finished_at=now,
        result_metadata=[1, 2, 3],  # type: ignore[arg-type]
    )
    db_session.add(job)
    with pytest.raises(IntegrityError):
        db_session.flush()
    db_session.rollback()

