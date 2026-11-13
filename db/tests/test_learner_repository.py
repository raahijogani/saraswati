"""Tests for LearnerRepository and multidimensional learner state domain component."""

import copy
import math
import threading
import uuid
from datetime import datetime, timezone, timedelta

import pytest
from sqlalchemy import func, select, text
from sqlalchemy.orm import Session, sessionmaker

from saraswati_db.models import (
    Concept,
    LearnerState,
    User,
    LEARNER_DIMENSIONS,
    default_learner_dimensions,
)
from saraswati_db.learner_repository import (
    Evidence,
    LearnerNotFoundError,
    LearnerRepository,
    LearnerSnapshot,
    LearnerValidationError,
)


def create_user(session: Session) -> User:
    user = User(id=uuid.uuid4())
    session.add(user)
    session.commit()
    return user


def create_concept(session: Session, owner_id: uuid.UUID, title: str = "Test Concept") -> Concept:
    concept = Concept(id=uuid.uuid4(), owner_id=owner_id, title=title)
    session.add(concept)
    session.commit()
    return concept


def test_get_absent_state_returns_default_unknown_without_insert(db_session):
    """Reading absent learner state returns default unknown snapshot without inserting a row."""
    user = create_user(db_session)
    concept = create_concept(db_session, user.id)

    repo = LearnerRepository(db_session, user.id)
    snapshot = repo.get(concept.id)

    assert isinstance(snapshot, LearnerSnapshot)
    assert snapshot.concept_id == concept.id
    assert snapshot.notes is None
    assert snapshot.history == []
    assert snapshot.updated_at is None

    # Check all five dimensions exist with default unknown state
    assert set(snapshot.dimensions.keys()) == set(LEARNER_DIMENSIONS)
    for dim in LEARNER_DIMENSIONS:
        dim_data = snapshot.dimensions[dim]
        assert dim_data["state"] == "unknown"
        assert dim_data["description"] is None
        assert dim_data["evidence"] == []
        assert dim_data["last_assessed_at"] is None
        assert dim_data["confidence"] is None
        assert dim_data["uncertainty"] is None

    # Verify no row was inserted into learner_states
    count = db_session.scalar(
        select(func.count())
        .select_from(LearnerState)
        .where(LearnerState.concept_id == concept.id)
    )
    assert count == 0


def test_generic_not_found_for_missing_and_foreign_concepts(db_session):
    """Foreign and missing concepts must raise identical generic LearnerNotFoundError with no IDs."""
    user1 = create_user(db_session)
    user2 = create_user(db_session)
    foreign_concept = create_concept(db_session, user2.id, "Foreign Concept")
    missing_id = uuid.uuid4()

    repo = LearnerRepository(db_session, user1.id)

    # Missing concept checks
    with pytest.raises(LearnerNotFoundError) as exc_missing_get:
        repo.get(missing_id)
    with pytest.raises(LearnerNotFoundError) as exc_missing_init:
        repo.initialize(missing_id)
    with pytest.raises(LearnerNotFoundError) as exc_missing_obs:
        repo.record_observation(
            missing_id,
            "recognition",
            state="unknown",
        )

    # Foreign concept checks
    with pytest.raises(LearnerNotFoundError) as exc_foreign_get:
        repo.get(foreign_concept.id)
    with pytest.raises(LearnerNotFoundError) as exc_foreign_init:
        repo.initialize(foreign_concept.id)
    with pytest.raises(LearnerNotFoundError) as exc_foreign_obs:
        repo.record_observation(
            foreign_concept.id,
            "recognition",
            state="unknown",
        )

    generic_msg = "Concept not found"
    assert str(exc_missing_get.value) == generic_msg
    assert str(exc_missing_init.value) == generic_msg
    assert str(exc_missing_obs.value) == generic_msg
    assert str(exc_foreign_get.value) == generic_msg
    assert str(exc_foreign_init.value) == generic_msg
    assert str(exc_foreign_obs.value) == generic_msg

    # Ensure no UUIDs leaked in error string
    for exc in (exc_missing_get, exc_foreign_get, exc_missing_init, exc_foreign_init):
        assert str(missing_id) not in str(exc.value)
        assert str(foreign_concept.id) not in str(exc.value)
        assert str(user1.id) not in str(exc.value)
        assert str(user2.id) not in str(exc.value)


def test_initialize_is_idempotent_and_stores_initial_scaffold(db_session):
    """Calling initialize creates five-dimension state row idempotently."""
    user = create_user(db_session)
    concept = create_concept(db_session, user.id)

    repo = LearnerRepository(db_session, user.id)
    snap1 = repo.initialize(concept.id)
    db_session.commit()

    assert snap1.concept_id == concept.id
    assert set(snap1.dimensions.keys()) == set(LEARNER_DIMENSIONS)
    for dim in LEARNER_DIMENSIONS:
        assert snap1.dimensions[dim]["state"] == "unknown"
        assert snap1.dimensions[dim]["confidence"] is None
        assert snap1.dimensions[dim]["uncertainty"] is None

    # Verify exactly 1 state row exists in DB
    count = db_session.scalar(
        select(func.count())
        .select_from(LearnerState)
        .where(LearnerState.concept_id == concept.id)
    )
    assert count == 1

    # Calling initialize a second time returns existing snapshot without error or duplication
    snap2 = repo.initialize(concept.id)
    db_session.commit()
    assert snap2.concept_id == concept.id

    count_after = db_session.scalar(
        select(func.count())
        .select_from(LearnerState)
        .where(LearnerState.concept_id == concept.id)
    )
    assert count_after == 1


def test_record_observation_all_five_dimensions(db_session):
    """Verify each of the 5 dimensions can be qualitatively assessed with evidence."""
    user = create_user(db_session)
    concept = create_concept(db_session, user.id)
    repo = LearnerRepository(db_session, user.id)

    for idx, dim in enumerate(LEARNER_DIMENSIONS):
        ev = Evidence(
            kind="assessment",
            reasoning=f"Demonstrated proficiency in {dim}",
            source_ref="test_run_1",
            quote=f"Quote for {dim}",
        )
        conf = 0.5 + (idx * 0.1)
        snap = repo.record_observation(
            concept.id,
            dim,
            state="assessed",
            description=f"Qualitative description for {dim}",
            evidence=[ev],
            confidence=conf,
            uncertainty="Minor doubt on edge cases",
        )
        assert snap.dimensions[dim]["state"] == "assessed"
        assert snap.dimensions[dim]["description"] == f"Qualitative description for {dim}"
        assert snap.dimensions[dim]["confidence"] == pytest.approx(conf)
        assert snap.dimensions[dim]["uncertainty"] == "Minor doubt on edge cases"
        assert len(snap.dimensions[dim]["evidence"]) == 1
        assert snap.dimensions[dim]["last_assessed_at"] is not None

    db_session.commit()

    # Verify all 5 dimensions remain assessed and intact in database
    reloaded = repo.get(concept.id)
    for dim in LEARNER_DIMENSIONS:
        assert reloaded.dimensions[dim]["state"] == "assessed"
        assert len(reloaded.dimensions[dim]["evidence"]) == 1
    assert len(reloaded.history) == 5


def test_fresh_unknown_vs_not_applicable_and_confidence_rejection(db_session):
    """unknown != not_applicable; neither can carry numerical confidence."""
    user = create_user(db_session)
    concept = create_concept(db_session, user.id)
    repo = LearnerRepository(db_session, user.id)

    # Initial fresh unknown snapshot
    fresh = repo.get(concept.id)
    assert fresh.dimensions["formal_derivation"]["state"] == "unknown"

    # not_applicable with qualitative explanation and evidence
    ev = Evidence(
        kind="document",
        reasoning="Scope analysis confirmed derivation is out of scope for introductory level",
    )
    snap = repo.record_observation(
        concept.id,
        "formal_derivation",
        state="not_applicable",
        description="Formal derivation excluded from learner track",
        evidence=[ev],
    )
    assert snap.dimensions["formal_derivation"]["state"] == "not_applicable"
    assert snap.dimensions["formal_derivation"]["confidence"] is None

    # Attempting to associate numerical confidence with unknown or not_applicable fails
    with pytest.raises(LearnerValidationError):
        repo.record_observation(
            concept.id,
            "formal_derivation",
            state="not_applicable",
            confidence=0.5,
        )

    with pytest.raises(LearnerValidationError):
        repo.record_observation(
            concept.id,
            "recognition",
            state="unknown",
            confidence=0.0,
        )


def test_evidence_append_history_immutability_and_preservation_of_other_dimensions(db_session):
    """Appending evidence accumulates in dimension; history records only new evidence; other dimensions untouched."""
    user = create_user(db_session)
    concept = create_concept(db_session, user.id)
    repo = LearnerRepository(db_session, user.id)

    ev1 = Evidence(kind="learner_response", reasoning="Answered first question")
    snap1 = repo.record_observation(
        concept.id,
        "recognition",
        state="assessed",
        description="Initial recognition evaluation",
        evidence=[ev1],
        confidence=0.7,
    )
    first_assessed_at = snap1.dimensions["recognition"]["last_assessed_at"]
    assert first_assessed_at is not None

    ev2 = Evidence(kind="assessment", reasoning="Answered follow-up question")
    observed_time2 = datetime(2026, 11, 12, 15, 0, 0, tzinfo=timezone.utc)
    snap2 = repo.record_observation(
        concept.id,
        "recognition",
        state="assessed",
        description="Updated recognition evaluation",
        evidence=[ev2],
        confidence=0.9,
        observed_at=observed_time2,
    )

    # Target dimension accumulated both evidence items
    dim_rec = snap2.dimensions["recognition"]
    assert len(dim_rec["evidence"]) == 2
    assert dim_rec["evidence"][0]["reasoning"] == "Answered first question"
    assert dim_rec["evidence"][1]["reasoning"] == "Answered follow-up question"
    assert dim_rec["last_assessed_at"] == observed_time2.isoformat()

    # History entries isolation: each history entry contains ONLY new evidence from that call
    assert len(snap2.history) == 2
    h1, h2 = snap2.history[0], snap2.history[1]
    assert h1["dimension"] == "recognition"
    assert len(h1["evidence"]) == 1
    assert h1["evidence"][0]["reasoning"] == "Answered first question"

    assert h2["dimension"] == "recognition"
    assert len(h2["evidence"]) == 1
    assert h2["evidence"][0]["reasoning"] == "Answered follow-up question"
    assert h2["observed_at"] == observed_time2.isoformat()

    # Other four dimensions remain in default unknown state
    for dim in ("conceptual_intuition", "formal_derivation", "problem_solving", "retention"):
        assert snap2.dimensions[dim]["state"] == "unknown"
        assert snap2.dimensions[dim]["evidence"] == []

    # Non-assessed observation retains previous last_assessed_at
    snap3 = repo.record_observation(
        concept.id,
        "recognition",
        state="unknown",
        description="Resetting recognition observation",
    )
    assert snap3.dimensions["recognition"]["state"] == "unknown"
    assert snap3.dimensions["recognition"]["last_assessed_at"] == observed_time2.isoformat()
    # Evidence is still preserved
    assert len(snap3.dimensions["recognition"]["evidence"]) == 2


def test_assessed_without_reason_or_evidence_rejection(db_session):
    """Assessed state requires nonempty qualitative description and at least one evidence item."""
    user = create_user(db_session)
    concept = create_concept(db_session, user.id)
    repo = LearnerRepository(db_session, user.id)

    ev = Evidence(kind="observation", reasoning="Observed behavior")

    # Assessed without description
    with pytest.raises(LearnerValidationError):
        repo.record_observation(
            concept.id,
            "recognition",
            state="assessed",
            description=None,
            evidence=[ev],
        )

    # Assessed with empty / whitespace description
    with pytest.raises(LearnerValidationError):
        repo.record_observation(
            concept.id,
            "recognition",
            state="assessed",
            description="   ",
            evidence=[ev],
        )

    # Assessed with no evidence on a fresh dimension
    with pytest.raises(LearnerValidationError):
        repo.record_observation(
            concept.id,
            "recognition",
            state="assessed",
            description="Valid qualitative reasoning",
            evidence=(),
        )

    # If dimension already has evidence from a previous step, assessed with evidence=() succeeds
    repo.record_observation(
        concept.id,
        "recognition",
        state="unknown",
        evidence=[ev],
    )
    snap = repo.record_observation(
        concept.id,
        "recognition",
        state="assessed",
        description="Now assessing based on accumulated evidence",
        evidence=(),
    )
    assert snap.dimensions["recognition"]["state"] == "assessed"
    assert len(snap.dimensions["recognition"]["evidence"]) == 1


def test_validation_rejects_malformed_inputs_without_partial_mutations(db_session):
    """Malformed evidence, invalid confidence, unaware datetimes, oversized data are rejected without mutation."""
    user = create_user(db_session)
    concept = create_concept(db_session, user.id)
    repo = LearnerRepository(db_session, user.id)

    valid_ev = Evidence(kind="observation", reasoning="Reasoning")

    # Confidence validation: bool rejected, nan/inf rejected, bounds rejected
    for bad_conf in (True, False, float("nan"), float("inf"), -0.01, 1.01, "0.5"):
        with pytest.raises(LearnerValidationError):
            repo.record_observation(
                concept.id,
                "recognition",
                state="assessed",
                description="Valid reason",
                evidence=[valid_ev],
                confidence=bad_conf,
            )

    # Unaware datetime rejected
    with pytest.raises(LearnerValidationError):
        repo.record_observation(
            concept.id,
            "recognition",
            state="assessed",
            description="Valid reason",
            evidence=[valid_ev],
            observed_at=datetime.now(),  # naive datetime
        )

    # Evidence validation: invalid kind, empty reasoning, bool reasoning, non-string quote
    with pytest.raises(LearnerValidationError):
        repo.record_observation(
            concept.id,
            "recognition",
            state="assessed",
            description="Valid reason",
            evidence=[Evidence(kind="unknown_kind", reasoning="Reason")],
        )
    with pytest.raises(LearnerValidationError):
        repo.record_observation(
            concept.id,
            "recognition",
            state="assessed",
            description="Valid reason",
            evidence=[Evidence(kind="observation", reasoning="  ")],
        )
    with pytest.raises(LearnerValidationError):
        repo.record_observation(
            concept.id,
            "recognition",
            state="assessed",
            description="Valid reason",
            evidence=[{"kind": "observation", "reasoning": "R", "unknown_key": "val"}],
        )

    # Oversized payload checks
    oversized_text = "x" * 65537
    oversized_uncertainty = "u" * 4097
    too_many_ev = [
        Evidence(kind="observation", reasoning=f"Reason {i}")
        for i in range(101)
    ]

    with pytest.raises(LearnerValidationError):
        repo.record_observation(
            concept.id,
            "recognition",
            state="assessed",
            description=oversized_text,
            evidence=[valid_ev],
        )
    with pytest.raises(LearnerValidationError):
        repo.record_observation(
            concept.id,
            "recognition",
            state="assessed",
            description="Valid",
            evidence=[valid_ev],
            uncertainty=oversized_uncertainty,
        )
    with pytest.raises(LearnerValidationError):
        repo.record_observation(
            concept.id,
            "recognition",
            state="assessed",
            description="Valid",
            evidence=too_many_ev,
        )

    # Verify no state row or partial mutations were persisted
    count = db_session.scalar(
        select(func.count())
        .select_from(LearnerState)
        .where(LearnerState.concept_id == concept.id)
    )
    assert count == 0


def test_returned_nested_data_mutations_do_not_alter_stored_row(db_session):
    """Mutating returned snapshot dictionaries does not affect the repository or database state."""
    user = create_user(db_session)
    concept = create_concept(db_session, user.id)
    repo = LearnerRepository(db_session, user.id)

    ev = Evidence(kind="observation", reasoning="Valid reasoning")
    snap = repo.record_observation(
        concept.id,
        "recognition",
        state="assessed",
        description="Genuine description",
        evidence=[ev],
    )
    db_session.commit()

    # Attempt in-memory tampering
    snap.dimensions["recognition"]["state"] = "tampered"
    snap.dimensions["recognition"]["description"] = "tampered description"
    snap.dimensions["recognition"]["evidence"].append({"tampered": True})
    snap.history.append({"tampered": "entry"})

    # Fetch fresh snapshot from repo
    fresh = repo.get(concept.id)
    assert fresh.dimensions["recognition"]["state"] == "assessed"
    assert fresh.dimensions["recognition"]["description"] == "Genuine description"
    assert len(fresh.dimensions["recognition"]["evidence"]) == 1
    assert len(fresh.history) == 1


def test_caller_rollback_semantics(db_session):
    """Caller rollback undoes observation and initialization, and repo never commits caller work."""
    user = create_user(db_session)
    concept = create_concept(db_session, user.id)
    repo = LearnerRepository(db_session, user.id)

    # Perform initialize and record_observation in caller transaction
    repo.initialize(concept.id)
    repo.record_observation(
        concept.id,
        "problem_solving",
        state="assessed",
        description="Solved quadratic equation",
        evidence=[Evidence(kind="learner_response", reasoning="Correct derivation")],
    )

    # Caller decides to roll back
    db_session.rollback()

    # Verify state row does not exist after rollback
    state_exists = db_session.scalar(
        select(LearnerState).where(LearnerState.concept_id == concept.id)
    )
    assert state_exists is None


def test_old_scaffold_records_and_malformed_stored_json_handling(db_session):
    """Support old scaffold lacking confidence/uncertainty, and reject corrupted stored JSON."""
    user = create_user(db_session)
    concept = create_concept(db_session, user.id)

    # Simulate old scaffold state created without confidence or uncertainty
    old_dims = default_learner_dimensions()
    state_row = LearnerState(
        id=uuid.uuid4(),
        owner_id=user.id,
        concept_id=concept.id,
        dimensions=old_dims,
        notes="Legacy notes",
        history=[],
    )
    db_session.add(state_row)
    db_session.commit()

    repo = LearnerRepository(db_session, user.id)
    snap = repo.get(concept.id)
    assert snap.notes == "Legacy notes"
    for dim in LEARNER_DIMENSIONS:
        assert snap.dimensions[dim]["confidence"] is None
        assert snap.dimensions[dim]["uncertainty"] is None

    # Test malformed non-object dimension
    state_row.dimensions = {
        dim: "not-an-object" for dim in LEARNER_DIMENSIONS
    }
    db_session.commit()
    with pytest.raises(LearnerValidationError):
        repo.get(concept.id)

    # Test invalid state string in dimension
    corrupted_dims = default_learner_dimensions()
    corrupted_dims["recognition"]["state"] = "mastered"  # invalid state
    state_row.dimensions = corrupted_dims
    db_session.commit()
    with pytest.raises(LearnerValidationError):
        repo.get(concept.id)

    # Test invalid non-list history
    valid_dims = default_learner_dimensions()
    state_row.dimensions = valid_dims
    state_row.history = "not-a-list"
    db_session.commit()
    with pytest.raises(LearnerValidationError):
        repo.get(concept.id)


def test_two_session_concurrency_racing_initialization_and_distinct_updates(engine):
    """Small bounded two-session concurrency test:

    Proves racing initialize and distinct dimension updates preserve both observations
    and create exactly one state row. Committed JSON survives database reload.
    """
    SessionLocal = sessionmaker(bind=engine)

    # Setup test user and concept with clean, isolated IDs
    setup_session = SessionLocal()
    user = User(id=uuid.uuid4())
    concept = Concept(id=uuid.uuid4(), owner_id=user.id, title="Concurrency Concept")
    setup_session.add(user)
    setup_session.add(concept)
    setup_session.commit()
    user_id = user.id
    concept_id = concept.id
    setup_session.close()

    try:
        # Part 1: Racing initialize
        barrier_init = threading.Barrier(2)
        exceptions_init: list[Exception] = []

        def worker_init():
            sess = SessionLocal()
            try:
                sess.execute(text("SET lock_timeout = '5s'"))
                repo = LearnerRepository(sess, user_id)
                barrier_init.wait(timeout=5.0)
                repo.initialize(concept_id)
                sess.commit()
            except Exception as e:
                sess.rollback()
                exceptions_init.append(e)
            finally:
                sess.close()

        t1 = threading.Thread(target=worker_init)
        t2 = threading.Thread(target=worker_init)
        t1.start()
        t2.start()
        t1.join(timeout=6.0)
        t2.join(timeout=6.0)

        assert not t1.is_alive()
        assert not t2.is_alive()
        assert len(exceptions_init) == 0

        # Verify exactly 1 state row exists
        verify_session = SessionLocal()
        count = verify_session.scalar(
            select(func.count())
            .select_from(LearnerState)
            .where(LearnerState.concept_id == concept_id)
        )
        assert count == 1
        verify_session.close()

        # Part 2: Concurrent updates to distinct dimensions
        barrier_update = threading.Barrier(2)
        exceptions_update: list[Exception] = []

        def worker_update(dimension: str, reasoning_text: str):
            sess = SessionLocal()
            try:
                sess.execute(text("SET lock_timeout = '5s'"))
                repo = LearnerRepository(sess, user_id)
                barrier_update.wait(timeout=5.0)
                repo.record_observation(
                    concept_id,
                    dimension,
                    state="assessed",
                    description=f"Assessment for {dimension}",
                    evidence=[Evidence(kind="assessment", reasoning=reasoning_text)],
                    confidence=0.85,
                )
                sess.commit()
            except Exception as e:
                sess.rollback()
                exceptions_update.append(e)
            finally:
                sess.close()

        t3 = threading.Thread(
            target=worker_update,
            args=("recognition", "Observation from thread 1"),
        )
        t4 = threading.Thread(
            target=worker_update,
            args=("problem_solving", "Observation from thread 2"),
        )
        t3.start()
        t4.start()
        t3.join(timeout=6.0)
        t4.join(timeout=6.0)

        assert not t3.is_alive()
        assert not t4.is_alive()
        assert len(exceptions_update) == 0

        # Part 3: Verify committed JSON survived reload and both observations are preserved
        check_session = SessionLocal()
        repo_check = LearnerRepository(check_session, user_id)
        final_snap = repo_check.get(concept_id)

        assert final_snap.dimensions["recognition"]["state"] == "assessed"
        assert final_snap.dimensions["recognition"]["evidence"][0]["reasoning"] == "Observation from thread 1"
        assert final_snap.dimensions["problem_solving"]["state"] == "assessed"
        assert final_snap.dimensions["problem_solving"]["evidence"][0]["reasoning"] == "Observation from thread 2"
        assert len(final_snap.history) == 2

        # Verify row count remains 1
        final_count = check_session.scalar(
            select(func.count())
            .select_from(LearnerState)
            .where(LearnerState.concept_id == concept_id)
        )
        assert final_count == 1

        check_session.close()
    finally:
        cleanup_session = SessionLocal()
        try:
            cleanup_session.execute(
                text("DELETE FROM learner_states WHERE concept_id = :cid"),
                {"cid": concept_id},
            )
            cleanup_session.execute(
                text("DELETE FROM concepts WHERE id = :cid"),
                {"cid": concept_id},
            )
            cleanup_session.execute(
                text("DELETE FROM users WHERE id = :uid"),
                {"uid": user_id},
            )
            cleanup_session.commit()
        except Exception:
            cleanup_session.rollback()
        finally:
            cleanup_session.close()


@pytest.mark.parametrize("operation", ["get", "initialize", "record_observation"])
def test_review_stored_boolean_evidence_cannot_support_assessment(db_session, operation):
    user = create_user(db_session)
    concept = create_concept(db_session, user.id)
    dims = default_learner_dimensions()
    dims["recognition"]["evidence"] = [True]
    db_session.add(LearnerState(owner_id=user.id, concept_id=concept.id, dimensions=dims, history=[]))
    db_session.commit()
    repo = LearnerRepository(db_session, user.id)
    with pytest.raises(LearnerValidationError):
        if operation == "record_observation":
            repo.record_observation(concept.id, "recognition", state="assessed", description="No qualitative evidence exists")
        else:
            getattr(repo, operation)(concept.id)


def test_review_initialize_does_not_silently_discard_unknown_stored_fields(db_session):
    user = create_user(db_session)
    concept = create_concept(db_session, user.id)
    dims = default_learner_dimensions()
    dims["recognition"]["reasoning_notes"] = {"insight": "Preserve this learner information"}
    row = LearnerState(owner_id=user.id, concept_id=concept.id, dimensions=dims, history=[])
    db_session.add(row)
    db_session.commit()
    with pytest.raises(LearnerValidationError):
        LearnerRepository(db_session, user.id).initialize(concept.id)
    db_session.expire_all()
    assert row.dimensions["recognition"]["reasoning_notes"]["insight"] == "Preserve this learner information"


def test_review_unhashable_stored_state_raises_typed_validation(db_session):
    user = create_user(db_session)
    concept = create_concept(db_session, user.id)
    dims = default_learner_dimensions()
    dims["recognition"]["state"] = []
    db_session.add(LearnerState(owner_id=user.id, concept_id=concept.id, dimensions=dims, history=[]))
    db_session.commit()
    with pytest.raises(LearnerValidationError):
        LearnerRepository(db_session, user.id).get(concept.id)


def test_review_evidence_limit_does_not_materialize_unbounded_iterables(db_session):
    user = create_user(db_session)
    concept = create_concept(db_session, user.id)
    consumed = []
    def source():
        for index in range(1000):
            consumed.append(index)
            if index >= 101:
                raise AssertionError("Evidence iterator consumed beyond bounded lookahead")
            yield Evidence(kind="observation", reasoning="Bounded observation")
    with pytest.raises(LearnerValidationError):
        LearnerRepository(db_session, user.id).record_observation(concept.id, "recognition", state="unknown", evidence=source())
    assert len(consumed) <= 101


def test_review_extreme_integer_confidence_raises_typed_validation(db_session):
    user = create_user(db_session)
    concept = create_concept(db_session, user.id)
    with pytest.raises(LearnerValidationError):
        LearnerRepository(db_session, user.id).record_observation(concept.id, "recognition", state="assessed", description="Reasoned observation", evidence=[Evidence(kind="observation", reasoning="Actual explanation")], confidence=10**1000)


def test_two_session_cached_state_refresh_on_observation(engine):
    """Proves that a session with cached state in its identity map reloads fresh

    data via populate_existing=True when another session commits an update.
    """
    SessionLocal = sessionmaker(bind=engine, expire_on_commit=False)
    setup_session = SessionLocal()
    user = User(id=uuid.uuid4())
    concept = Concept(id=uuid.uuid4(), owner_id=user.id, title="Cached State Concept")
    setup_session.add(user)
    setup_session.add(concept)
    setup_session.commit()
    user_id = user.id
    concept_id = concept.id
    setup_session.close()

    sess1 = sess2 = check_sess = None
    try:
        sess1 = SessionLocal()
        sess2 = SessionLocal()

        repo1 = LearnerRepository(sess1, user_id)
        repo2 = LearnerRepository(sess2, user_id)

        # Sess1 initializes the concept state
        repo1.initialize(concept_id)
        sess1.commit()

        # Pin a genuinely stale ORM entity; weak identity-map refs alone do not
        # prove refresh, and expire-on-commit must not mask this regression.
        cached_state = sess1.scalar(select(LearnerState).where(LearnerState.concept_id == concept_id))
        assert cached_state.dimensions["recognition"]["state"] == "unknown"

        # Sess2 records observation on recognition and commits
        repo2.record_observation(
            concept_id,
            "recognition",
            state="assessed",
            description="Recognition observed by session 2",
            evidence=[Evidence(kind="observation", reasoning="Reason from session 2")],
        )
        sess2.commit()

        assert cached_state.dimensions["recognition"]["state"] == "unknown"
        # Sess1 (with learner state cached in identity map) records observation on problem_solving
        repo1.record_observation(
            concept_id,
            "problem_solving",
            state="assessed",
            description="Problem solving observed by session 1",
            evidence=[Evidence(kind="observation", reasoning="Reason from session 1")],
        )
        sess1.commit()

        # Verify both observations exist in a fresh check
        check_sess = SessionLocal()
        repo_check = LearnerRepository(check_sess, user_id)
        snap = repo_check.get(concept_id)

        assert snap.dimensions["recognition"]["state"] == "assessed"
        assert snap.dimensions["recognition"]["description"] == "Recognition observed by session 2"
        assert snap.dimensions["problem_solving"]["state"] == "assessed"
        assert snap.dimensions["problem_solving"]["description"] == "Problem solving observed by session 1"
        assert len(snap.history) == 2

        sess1.close()
        sess2.close()
        check_sess.close()
    finally:
        for session in (sess1, sess2, check_sess):
            if session is not None:
                session.close()
        clean_sess = SessionLocal()
        try:
            clean_sess.execute(
                text("DELETE FROM learner_states WHERE concept_id = :cid"),
                {"cid": concept_id},
            )
            clean_sess.execute(
                text("DELETE FROM concepts WHERE id = :cid"),
                {"cid": concept_id},
            )
            clean_sess.execute(
                text("DELETE FROM users WHERE id = :uid"),
                {"uid": user_id},
            )
            clean_sess.commit()
        except Exception:
            clean_sess.rollback()
        finally:
            clean_sess.close()


def test_malformed_stored_history_and_timestamps_raise_typed_validation(db_session):
    """Corrupted timestamps and malformed history records raise typed sanitized LearnerValidationError."""
    user = create_user(db_session)
    concept = create_concept(db_session, user.id)
    repo = LearnerRepository(db_session, user.id)

    # 1. Stored dimension with naive last_assessed_at
    dims = default_learner_dimensions()
    dims["recognition"]["last_assessed_at"] = "2026-11-12T12:00:00"  # naive, lacks tz
    row = LearnerState(owner_id=user.id, concept_id=concept.id, dimensions=dims, history=[])
    db_session.add(row)
    db_session.commit()
    with pytest.raises(LearnerValidationError):
        repo.get(concept.id)

    # 2. Stored dimension with invalid boolean last_assessed_at
    dims["recognition"]["last_assessed_at"] = True
    row.dimensions = dims
    db_session.commit()
    with pytest.raises(LearnerValidationError):
        repo.get(concept.id)

    # Reset dimensions to valid scaffold
    dims["recognition"]["last_assessed_at"] = None
    row.dimensions = dims

    # 3. Stored history entry with invalid UUID
    row.history = [{
        "id": "not-a-valid-uuid",
        "dimension": "recognition",
        "state": "unknown",
        "description": None,
        "evidence": [],
        "observed_at": "2026-11-12T12:00:00+00:00",
    }]
    db_session.commit()
    with pytest.raises(LearnerValidationError):
        repo.get(concept.id)

    # 4. Stored history entry with unknown dimension
    row.history = [{
        "id": str(uuid.uuid4()),
        "dimension": "unknown_dim",
        "state": "unknown",
        "description": None,
        "evidence": [],
        "observed_at": "2026-11-12T12:00:00+00:00",
    }]
    db_session.commit()
    with pytest.raises(LearnerValidationError):
        repo.get(concept.id)

    # 5. Stored history entry with unknown state
    row.history = [{
        "id": str(uuid.uuid4()),
        "dimension": "recognition",
        "state": "mastered",
        "description": None,
        "evidence": [],
        "observed_at": "2026-11-12T12:00:00+00:00",
    }]
    db_session.commit()
    with pytest.raises(LearnerValidationError):
        repo.get(concept.id)

    # 6. Stored history entry assessed lacking description
    row.history = [{
        "id": str(uuid.uuid4()),
        "dimension": "recognition",
        "state": "assessed",
        "description": None,
        "evidence": [],
        "observed_at": "2026-11-12T12:00:00+00:00",
    }]
    db_session.commit()
    with pytest.raises(LearnerValidationError):
        repo.get(concept.id)

    # 7. Stored history entry with naive observed_at
    row.history = [{
        "id": str(uuid.uuid4()),
        "dimension": "recognition",
        "state": "unknown",
        "description": None,
        "evidence": [],
        "observed_at": "2026-11-12T12:00:00",  # naive
    }]
    db_session.commit()
    with pytest.raises(LearnerValidationError):
        repo.get(concept.id)

    # 8. Stored history entry with unknown key
    row.history = [{
        "id": str(uuid.uuid4()),
        "dimension": "recognition",
        "state": "unknown",
        "description": None,
        "evidence": [],
        "observed_at": "2026-11-12T12:00:00+00:00",
        "unsupported_extra_key": "val",
    }]
    db_session.commit()
    with pytest.raises(LearnerValidationError):
        repo.get(concept.id)

    # 9. Stored history entry with invalid evidence item
    row.history = [{
        "id": str(uuid.uuid4()),
        "dimension": "recognition",
        "state": "unknown",
        "description": None,
        "evidence": [True],
        "observed_at": "2026-11-12T12:00:00+00:00",
    }]
    db_session.commit()
    with pytest.raises(LearnerValidationError):
        repo.get(concept.id)


def test_assessed_stored_records_lacking_qualitative_evidence_or_description_rejected(db_session):
    """Assessed stored dimensions must have qualitative description and at least one meaningful evidence item."""
    user = create_user(db_session)
    concept = create_concept(db_session, user.id)
    repo = LearnerRepository(db_session, user.id)

    # Assessed with empty evidence list
    dims = default_learner_dimensions()
    dims["recognition"]["state"] = "assessed"
    dims["recognition"]["description"] = "Valid description"
    dims["recognition"]["evidence"] = []
    row = LearnerState(owner_id=user.id, concept_id=concept.id, dimensions=dims, history=[])
    db_session.add(row)
    db_session.commit()
    with pytest.raises(LearnerValidationError):
        repo.get(concept.id)

    # Assessed with description=None
    valid_ev = {"kind": "assessment", "reasoning": "Reasoning"}
    dims["recognition"]["evidence"] = [valid_ev]
    dims["recognition"]["description"] = None
    row.dimensions = dims
    db_session.commit()
    with pytest.raises(LearnerValidationError):
        repo.get(concept.id)

    # Assessed with empty whitespace description
    dims["recognition"]["description"] = "    "
    row.dimensions = dims
    db_session.commit()
    with pytest.raises(LearnerValidationError):
        repo.get(concept.id)

    # Assessed with empty dict evidence
    dims["recognition"]["description"] = "Valid description"
    dims["recognition"]["evidence"] = [{}]
    row.dimensions = dims
    db_session.commit()
    with pytest.raises(LearnerValidationError):
        repo.get(concept.id)

    # Assessed with boolean correctness evidence
    dims["recognition"]["evidence"] = [{"correct": True}]
    row.dimensions = dims
    db_session.commit()
    with pytest.raises(LearnerValidationError):
        repo.get(concept.id)


def test_cumulative_evidence_exceeding_100_across_separate_observations_succeeds(db_session):
    """Cumulative stored evidence can grow beyond 100 across separate observations (<= 100 each)."""
    user = create_user(db_session)
    concept = create_concept(db_session, user.id)
    repo = LearnerRepository(db_session, user.id)

    batch1 = [Evidence(kind="observation", reasoning=f"Batch 1 item {i}") for i in range(60)]
    batch2 = [Evidence(kind="observation", reasoning=f"Batch 2 item {i}") for i in range(60)]

    repo.record_observation(
        concept.id,
        "recognition",
        state="assessed",
        description="First 60 items",
        evidence=batch1,
    )
    repo.record_observation(
        concept.id,
        "recognition",
        state="assessed",
        description="Next 60 items (cumulative 120)",
        evidence=batch2,
    )
    db_session.commit()

    # Reading snapshot loads 120 evidence items without error
    snap = repo.get(concept.id)
    assert len(snap.dimensions["recognition"]["evidence"]) == 120
    assert len(snap.history) == 2

    # A subsequent observation with 1 new item succeeds and preserves all 121 items
    snap_after = repo.record_observation(
        concept.id,
        "recognition",
        state="assessed",
        description="Final observation",
        evidence=[Evidence(kind="assessment", reasoning="121st item")],
    )
    assert len(snap_after.dimensions["recognition"]["evidence"]) == 121
    assert len(snap_after.history) == 3


def test_no_silent_partial_mutations_and_reload_original_data_on_rejected_mutation(db_session):
    """Mutations rejected by validation leave stored database row unchanged and original data intact."""
    user = create_user(db_session)
    concept = create_concept(db_session, user.id)
    repo = LearnerRepository(db_session, user.id)

    # Initial valid observation
    initial_snap = repo.record_observation(
        concept.id,
        "recognition",
        state="assessed",
        description="Initial genuine observation",
        evidence=[Evidence(kind="observation", reasoning="Initial proof")],
        confidence=0.75,
    )
    db_session.commit()

    # Attempting an observation with invalid confidence fails and leaves DB unchanged
    with pytest.raises(LearnerValidationError):
        repo.record_observation(
            concept.id,
            "recognition",
            state="assessed",
            description="Invalid confidence attempt",
            evidence=[Evidence(kind="observation", reasoning="Attempt")],
            confidence=10**1000,
        )

    db_session.expire_all()
    fresh = repo.get(concept.id)
    assert fresh.dimensions["recognition"]["description"] == "Initial genuine observation"
    assert fresh.dimensions["recognition"]["confidence"] == pytest.approx(0.75)
    assert len(fresh.dimensions["recognition"]["evidence"]) == 1
    assert len(fresh.history) == 1

    # Tamper stored state row with unsupported key in dimension
    state_row = db_session.scalar(select(LearnerState).where(LearnerState.concept_id == concept.id))
    tampered_dims = copy.deepcopy(state_row.dimensions)
    tampered_dims["recognition"]["unsupported_learner_metadata"] = {"grade": "A"}
    state_row.dimensions = tampered_dims
    db_session.commit()

    # Calling initialize or record_observation rejects and does not wipe the unsupported key
    with pytest.raises(LearnerValidationError):
        repo.initialize(concept.id)

    db_session.expire_all()
    reloaded_row = db_session.scalar(select(LearnerState).where(LearnerState.concept_id == concept.id))
    assert "unsupported_learner_metadata" in reloaded_row.dimensions["recognition"]
    assert reloaded_row.dimensions["recognition"]["unsupported_learner_metadata"]["grade"] == "A"


@pytest.mark.parametrize("invalid_field", ["dimension", "state", "evidence"])
def test_invalid_enum_errors_do_not_echo_payloads(db_session, invalid_field):
    user = create_user(db_session)
    concept = create_concept(db_session, user.id)
    marker = "PRIVATE-LEARNER-PAYLOAD-NOT-FOR-ERRORS"
    arguments = {"dimension": "recognition", "state": "unknown"}
    arguments[invalid_field] = (
        [Evidence(kind=marker, reasoning="Reasoned observation")]
        if invalid_field == "evidence" else marker
    )
    with pytest.raises(LearnerValidationError) as error:
        LearnerRepository(db_session, user.id).record_observation(concept.id, **arguments)
    assert marker not in str(error.value)
