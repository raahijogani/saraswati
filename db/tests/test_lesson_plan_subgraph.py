"""Verify compact, bounded lesson-plan subgraph projections in PostgreSQL."""

from contextlib import contextmanager
from dataclasses import FrozenInstanceError
from unittest.mock import Mock
from uuid import UUID, uuid4

import pytest
from sqlalchemy import event
from sqlalchemy.orm import Session

from saraswati_db.graph_repository import (
    ConceptSummary,
    EdgeSummary,
    GraphNotFoundError,
    GraphRepository,
    LessonPlanSubgraph,
    LessonPlanSummary,
)
from saraswati_db.models import Concept, ConceptEdge, EdgeType, LessonPlan, LessonPlanMembership, User


def _plan(session: Session, owner: UUID, target: ConceptSummary, *members: ConceptSummary):
    plan = LessonPlanSummary(uuid4(), target.title + " plan", target.id)
    session.add(LessonPlan(
        id=plan.id, owner_id=owner, target_concept_id=target.id, title=plan.title,
        description="Private plan description",
    ))
    session.flush()
    session.add_all(LessonPlanMembership(
        owner_id=owner, plan_id=plan.id, concept_id=member.id,
    ) for member in members)
    session.flush()
    return plan


@pytest.fixture
def topology(db_session: Session):
    owner = uuid4()
    db_session.add(User(id=owner))
    db_session.flush()
    a, b, c, outside, target = (
        ConceptSummary(UUID(int=i), title)
        for i, title in enumerate(("A", "B", "C", "Outside", "Target"), 1)
    )
    db_session.add_all(Concept(id=node.id, owner_id=owner, title=node.title, description="Private concept")
                       for node in (target, a, b, c, outside))
    db_session.flush()
    plan = _plan(db_session, owner, target, c, target, b, a)
    other = _plan(db_session, owner, outside, a)

    links = [(target, a), (target, b), (a, c), (a, c), (b, c), (c, target)]
    edges = tuple(EdgeSummary(UUID(int=i), source.id, dest.id, edge_type)
                  for i, ((source, dest), edge_type) in enumerate(zip(links, EdgeType, strict=True), 10))
    outside_edge = EdgeSummary(UUID(int=1), a.id, outside.id, EdgeType.PREREQUISITE_OF)
    incoming_edge = EdgeSummary(UUID(int=2), outside.id, target.id, EdgeType.IMPLIES)
    db_session.add_all(ConceptEdge(
        id=edge.id, owner_id=owner, source_concept_id=edge.source_concept_id,
        target_concept_id=edge.target_concept_id, edge_type=edge.edge_type,
    ) for edge in (outside_edge, incoming_edge, *reversed(edges)))
    db_session.flush()
    return GraphRepository(db_session, owner), plan, other, (target, a, b, c, outside), edges, outside_edge


@contextmanager
def _capture(session: Session):
    connection = session.connection()
    statements = []

    def capture(_, cursor, statement, parameters, context, executemany):
        columns = tuple(col.name for col in (cursor.description or ()))
        statements.append((" ".join(statement.lower().split()), parameters, columns))

    event.listen(connection, "after_cursor_execute", capture)
    try:
        yield statements
    finally:
        event.remove(connection, "after_cursor_execute", capture)


def test_target_first_and_only_induced_typed_edges(topology):
    repo, plan, other, (target, a, b, c, outside), edges, outside_edge = topology
    full = repo.get_lesson_plan_subgraph(plan.id, max_nodes=4, max_edges=6)
    assert full == LessonPlanSubgraph(plan, (target, a, b, c), edges, False)
    assert repo.get_lesson_plan_subgraph(other.id, max_nodes=500, max_edges=2000) == (
        LessonPlanSubgraph(other, (outside, a), (outside_edge,), False)
    )
    with pytest.raises(FrozenInstanceError):
        full.truncated = True


def test_independent_and_combined_truncation(topology):
    repo, plan, _, (target, a, b, c, _), edges, _ = topology
    assert repo.get_lesson_plan_subgraph(plan.id, max_nodes=1) == LessonPlanSubgraph(plan, (target,), (), True)
    assert repo.get_lesson_plan_subgraph(plan.id, max_nodes=3) == (
        LessonPlanSubgraph(plan, (target, a, b), edges[:2], True)
    )
    assert repo.get_lesson_plan_subgraph(plan.id, max_nodes=4, max_edges=1) == (
        LessonPlanSubgraph(plan, (target, a, b, c), edges[:1], True)
    )
    assert repo.get_lesson_plan_subgraph(plan.id, max_nodes=3, max_edges=1) == (
        LessonPlanSubgraph(plan, (target, a, b), edges[:1], True)
    )


def test_foreign_and_missing_plans_match_at_one_query(db_session: Session, topology):
    _, plan, _, _, _, _ = topology
    owner = uuid4()
    db_session.add(User(id=owner))
    db_session.flush()
    target = ConceptSummary(uuid4(), "Solo")
    db_session.add(Concept(id=target.id, owner_id=owner, title=target.title))
    db_session.flush()
    solo = _plan(db_session, owner, target)
    repo = GraphRepository(db_session, owner)
    assert repo.get_lesson_plan_subgraph(solo.id, max_nodes=1, max_edges=1) == (
        LessonPlanSubgraph(solo, (target,), (), False)
    )
    for unavailable in (plan.id, uuid4()):
        with _capture(db_session) as statements:
            with pytest.raises(GraphNotFoundError, match="^Lesson plan not found$"):
                repo.get_lesson_plan_subgraph(unavailable)
        assert len(statements) == 1


def test_three_bounded_selects_no_autoflush_or_payloads(db_session: Session, topology):
    repo, plan, _, _, _, _ = topology
    pending = User(id=uuid4())
    db_session.add(pending)
    with _capture(db_session) as statements:
        repo.get_lesson_plan_subgraph(plan.id, max_nodes=50, max_edges=100)
    assert pending in db_session.new
    (plan_sql, _, plan_cols), (member_sql, member_params, member_cols), (edge_sql, edge_params, edge_cols) = statements
    assert plan_cols == ("id", "title", "target_concept_id", "title_1")
    assert member_cols == ("id", "title")
    assert edge_cols == ("id", "source_concept_id", "target_concept_id", "edge_type")
    assert all(sql.startswith("select ") and " for " not in sql for sql in (plan_sql, member_sql, edge_sql))
    assert "concepts.owner_id = lesson_plans.owner_id" in plan_sql
    assert "lesson_plan_memberships.owner_id = concepts.owner_id" in member_sql
    assert " limit " in member_sql and 50 in member_params.values()
    assert " limit " in edge_sql and 101 in edge_params.values()


class _CustomInt(int):
    pass


@pytest.mark.parametrize("key,value,message", [
    ("plan_id", str(UUID(int=1)), "plan_id must be a UUID"),
    ("plan_id", None, "plan_id must be a UUID"),
    *(("max_nodes", value, "max_nodes must be an integer between 1 and 500")
      for value in (0, 501, True, 1.5, "2", _CustomInt(2))),
    *(("max_edges", value, "max_edges must be an integer between 1 and 2000")
      for value in (0, 2001, False, None, [], _CustomInt(2))),
])
def test_validation_before_sql(key, value, message):
    session = Mock(spec=Session)
    repo = GraphRepository(session, uuid4())
    kwargs = {"plan_id": uuid4(), key: value}
    with pytest.raises(ValueError, match=f"^{message}$"):
        repo.get_lesson_plan_subgraph(**kwargs)
    session.execute.assert_not_called()
