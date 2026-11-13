"""Database integrity and ownership enforcement tests."""

import uuid
import pytest
from sqlalchemy.exc import IntegrityError

from saraswati_db.models import (
    Concept,
    ConceptEdge,
    EdgeType,
    LearnerState,
    LessonPlan,
    LessonPlanMembership,
    User,
    default_learner_dimensions,
)
from sqlalchemy import inspect


def test_schema_tables_and_indexes_exist(engine):
    """Verify all expected tables and indexes are created by migration."""
    inspector = inspect(engine)
    tables = set(inspector.get_table_names())
    expected_tables = {
        "users",
        "concepts",
        "concept_edges",
        "lesson_plans",
        "lesson_plan_memberships",
        "learner_states",
    }
    assert expected_tables.issubset(tables)

    # Check indexes on concept_edges
    edge_indexes = {ix["name"] for ix in inspector.get_indexes("concept_edges")}
    assert "ix_concept_edges_traversal_source" in edge_indexes
    assert "ix_concept_edges_traversal_target" in edge_indexes
    assert "ix_concept_edges_owner_id" in edge_indexes

    # Check indexes on lesson_plan_memberships
    membership_indexes = {ix["name"] for ix in inspector.get_indexes("lesson_plan_memberships")}
    assert "ix_lesson_plan_memberships_plan_id" in membership_indexes
    assert "ix_lesson_plan_memberships_concept_id" in membership_indexes



def create_user(db_session) -> User:
    user = User(id=uuid.uuid4())
    db_session.add(user)
    db_session.commit()
    return user


def create_concept(db_session, owner_id: uuid.UUID, title: str) -> Concept:
    concept = Concept(id=uuid.uuid4(), owner_id=owner_id, title=title)
    db_session.add(concept)
    db_session.commit()
    return concept


def test_duplicate_concept_edge_rejected(db_session):
    """Unique directed (owner, source, target, type) constraint check."""
    user = create_user(db_session)
    c1 = create_concept(db_session, user.id, "Concept 1")
    c2 = create_concept(db_session, user.id, "Concept 2")

    edge1 = ConceptEdge(
        owner_id=user.id,
        source_concept_id=c1.id,
        target_concept_id=c2.id,
        edge_type=EdgeType.PREREQUISITE_OF,
    )
    db_session.add(edge1)
    db_session.commit()

    edge2 = ConceptEdge(
        owner_id=user.id,
        source_concept_id=c1.id,
        target_concept_id=c2.id,
        edge_type=EdgeType.PREREQUISITE_OF,
    )
    db_session.add(edge2)
    with pytest.raises(IntegrityError):
        db_session.commit()
    db_session.rollback()


def test_duplicate_plan_membership_rejected(db_session):
    """Unique (plan, concept) membership constraint check."""
    user = create_user(db_session)
    target = create_concept(db_session, user.id, "Target Concept")
    c1 = create_concept(db_session, user.id, "Member Concept 1")

    plan = LessonPlan(
        owner_id=user.id,
        target_concept_id=target.id,
        title="Introductory Plan",
    )
    db_session.add(plan)
    db_session.commit()

    m1 = LessonPlanMembership(owner_id=user.id, plan_id=plan.id, concept_id=c1.id)
    db_session.add(m1)
    db_session.commit()

    m2 = LessonPlanMembership(owner_id=user.id, plan_id=plan.id, concept_id=c1.id)
    db_session.add(m2)
    with pytest.raises(IntegrityError):
        db_session.commit()
    db_session.rollback()


def test_cross_owner_edge_rejected(db_session):
    """Enforce owner-aware FKs: edges cannot span different users' concepts."""
    user1 = create_user(db_session)
    user2 = create_user(db_session)

    c1 = create_concept(db_session, user1.id, "User 1 Concept")
    c2 = create_concept(db_session, user2.id, "User 2 Concept")

    # user1 tries to link their concept c1 to user2's concept c2
    edge_u1 = ConceptEdge(
        owner_id=user1.id,
        source_concept_id=c1.id,
        target_concept_id=c2.id,
        edge_type=EdgeType.PREREQUISITE_OF,
    )
    db_session.add(edge_u1)
    with pytest.raises(IntegrityError):
        db_session.commit()
    db_session.rollback()

    # user2 tries to link user1's concept c1 to their concept c2
    edge_u2 = ConceptEdge(
        owner_id=user2.id,
        source_concept_id=c1.id,
        target_concept_id=c2.id,
        edge_type=EdgeType.PREREQUISITE_OF,
    )
    db_session.add(edge_u2)
    with pytest.raises(IntegrityError):
        db_session.commit()
    db_session.rollback()


def test_cross_owner_lesson_plan_target_rejected(db_session):
    """Enforce owner-aware FKs: lesson plan target must belong to plan owner."""
    user1 = create_user(db_session)
    user2 = create_user(db_session)

    c2 = create_concept(db_session, user2.id, "User 2 Concept")

    # user1 creates plan targeting user2's concept
    plan = LessonPlan(
        owner_id=user1.id,
        target_concept_id=c2.id,
        title="Illegal Cross-owner Plan",
    )
    db_session.add(plan)
    with pytest.raises(IntegrityError):
        db_session.commit()
    db_session.rollback()


def test_cross_owner_plan_membership_rejected(db_session):
    """Enforce owner-aware FKs: memberships cannot link cross-owner plans or concepts."""
    user1 = create_user(db_session)
    user2 = create_user(db_session)

    c1 = create_concept(db_session, user1.id, "User 1 Concept")
    c2 = create_concept(db_session, user2.id, "User 2 Concept")

    plan1 = LessonPlan(owner_id=user1.id, target_concept_id=c1.id, title="User 1 Plan")
    db_session.add(plan1)
    db_session.commit()

    # user1 tries to add user2's concept to user1's plan
    m_cross_concept = LessonPlanMembership(
        owner_id=user1.id, plan_id=plan1.id, concept_id=c2.id
    )
    db_session.add(m_cross_concept)
    with pytest.raises(IntegrityError):
        db_session.commit()
    db_session.rollback()

    # user2 tries to claim user1's plan with user2's concept
    m_cross_plan = LessonPlanMembership(
        owner_id=user2.id, plan_id=plan1.id, concept_id=c2.id
    )
    db_session.add(m_cross_plan)
    with pytest.raises(IntegrityError):
        db_session.commit()
    db_session.rollback()


def test_cross_owner_learner_state_rejected(db_session):
    """Enforce owner-aware FKs: learner state concept must match owner."""
    user1 = create_user(db_session)
    user2 = create_user(db_session)

    c2 = create_concept(db_session, user2.id, "User 2 Concept")

    # user1 creates learner state for user2's concept
    state = LearnerState(
        owner_id=user1.id,
        concept_id=c2.id,
        dimensions=default_learner_dimensions(),
    )
    db_session.add(state)
    with pytest.raises(IntegrityError):
        db_session.commit()
    db_session.rollback()


def test_same_concept_multiple_same_owner_plans_allowed(db_session):
    """Nodes may be members of multiple plans without single-plan restriction."""
    user = create_user(db_session)
    shared_concept = create_concept(db_session, user.id, "Shared Prerequisite")
    target1 = create_concept(db_session, user.id, "Target 1")
    target2 = create_concept(db_session, user.id, "Target 2")

    plan1 = LessonPlan(owner_id=user.id, target_concept_id=target1.id, title="Plan 1")
    plan2 = LessonPlan(owner_id=user.id, target_concept_id=target2.id, title="Plan 2")
    db_session.add_all([plan1, plan2])
    db_session.commit()

    m1 = LessonPlanMembership(
        owner_id=user.id, plan_id=plan1.id, concept_id=shared_concept.id
    )
    m2 = LessonPlanMembership(
        owner_id=user.id, plan_id=plan2.id, concept_id=shared_concept.id
    )
    db_session.add_all([m1, m2])
    db_session.commit()

    memberships = (
        db_session.query(LessonPlanMembership)
        .filter_by(concept_id=shared_concept.id)
        .all()
    )
    assert len(memberships) == 2
    assert {m.plan_id for m in memberships} == {plan1.id, plan2.id}


def test_learner_state_dimensions_valid_and_check_constraint(db_session):
    """Verify 5 dimensions payload and DB check constraint."""
    user = create_user(db_session)
    concept = create_concept(db_session, user.id, "Calculus 1")

    # Valid learner state with customized evidence & unknown/not_applicable states
    payload = {
        "recognition": {
            "state": "assessed",
            "description": "Recognizes standard notation and definitions",
            "evidence": ["Quiz 1 Q1: correctly identified notation"],
        },
        "conceptual_intuition": {
            "state": "assessed",
            "description": "Intuition on limits needs scaffolding with geometric visualizers",
            "evidence": ["Discussion session: struggled with epsilon-delta intuition"],
        },
        "formal_derivation": {
            "state": "not_applicable",
            "description": "Formal epsilon-delta derivation deferred for introductory track",
            "evidence": [],
        },
        "problem_solving": {
            "state": "assessed",
            "description": "Can compute derivative of polynomials reliably",
            "evidence": ["Problem set 2, score 9/10"],
        },
        "retention": {
            "state": "unknown",
            "description": "Awaiting retention spaced interval probe",
            "evidence": [],
        },
    }

    state = LearnerState(
        owner_id=user.id,
        concept_id=concept.id,
        dimensions=payload,
        notes="Student requested visual geometric explanations",
        history=[
            {"timestamp": "2026-11-12T19:00:00Z", "event": "initial_probe", "dimension": "recognition"}
        ],
    )
    db_session.add(state)
    db_session.commit()

    loaded = db_session.query(LearnerState).filter_by(concept_id=concept.id).one()
    assert loaded.dimensions["recognition"]["state"] == "assessed"
    assert loaded.dimensions["formal_derivation"]["state"] == "not_applicable"
    assert loaded.dimensions["retention"]["state"] == "unknown"

    # Now verify CHECK constraint rejects payload missing required dimension keys
    concept2 = create_concept(db_session, user.id, "Calculus 2")
    invalid_payload = {
        "recognition": {"state": "assessed"},
        # missing conceptual_intuition, formal_derivation, problem_solving, retention
    }
    invalid_state = LearnerState(
        owner_id=user.id,
        concept_id=concept2.id,
        dimensions=invalid_payload,
    )
    db_session.add(invalid_state)
    with pytest.raises(IntegrityError):
        db_session.commit()
    db_session.rollback()


def test_self_loop_edge_rejected(db_session):
    """Check constraint prevents self-loop edge."""
    user = create_user(db_session)
    c1 = create_concept(db_session, user.id, "Self loop test")

    edge = ConceptEdge(
        owner_id=user.id,
        source_concept_id=c1.id,
        target_concept_id=c1.id,
        edge_type=EdgeType.PREREQUISITE_OF,
    )
    db_session.add(edge)
    with pytest.raises(IntegrityError):
        db_session.commit()
    db_session.rollback()
