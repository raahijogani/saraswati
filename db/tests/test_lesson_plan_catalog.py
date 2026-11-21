"""Check the lightweight lesson-plan catalog against PostgreSQL."""

from dataclasses import FrozenInstanceError
from unittest.mock import Mock
from uuid import UUID, uuid4

import pytest
from sqlalchemy import event
from sqlalchemy.orm import Session

from saraswati_db.graph_repository import GraphRepository, LessonPlanSummary, Page
from saraswati_db.models import Concept, LessonPlan, User


def _seed(session: Session, *numbers: int) -> tuple[GraphRepository, list[LessonPlanSummary]]:
    owner, target = uuid4(), uuid4()
    session.add(User(id=owner))
    session.flush()
    session.add(Concept(id=target, owner_id=owner, title="Target", description="Target details"))
    session.flush()
    summaries = []
    for number in numbers:
        summary = LessonPlanSummary(UUID(int=number), f"Plan {number}", target)
        session.add(LessonPlan(
            id=summary.id, owner_id=owner, target_concept_id=target,
            title=summary.title, description="Private curriculum details",
        ))
        summaries.append(summary)
    session.flush()
    return GraphRepository(session, owner), summaries


def test_owner_isolation_and_numeric_keyset(db_session: Session):
    repo, (last, first, middle) = _seed(db_session, 50, 10, 30)
    foreign_repo, (foreign,) = _seed(db_session, 20)

    assert repo.list_lesson_plans(limit=1) == Page([first], first.id)
    assert repo.list_lesson_plans(limit=2, after_id=first.id) == Page([middle, last], None)
    assert repo.list_lesson_plans(after_id=last.id) == Page([], None)
    assert repo.list_lesson_plans(limit=500) == Page([first, middle, last], None)
    assert foreign_repo.list_lesson_plans() == Page([foreign], None)
    assert repo.list_lesson_plans(after_id=foreign.id) == Page([middle, last], None)
    assert repo.list_lesson_plans(after_id=UUID(int=21)) == Page([middle, last], None)


def test_one_bounded_projection_without_autoflush(db_session: Session):
    repo, (first, _) = _seed(db_session, 10, 30)
    pending = User(id=uuid4())
    db_session.add(pending)
    connection = db_session.connection()
    statements = []

    def capture(_, cursor, statement, parameters, context, executemany):
        columns = tuple(column.name for column in (cursor.description or ()))
        statements.append((" ".join(statement.lower().split()), parameters, columns))

    event.listen(connection, "after_cursor_execute", capture)
    try:
        page = repo.list_lesson_plans(limit=1)
    finally:
        event.remove(connection, "after_cursor_execute", capture)

    assert pending in db_session.new
    assert page == Page([first], first.id)
    with pytest.raises(FrozenInstanceError):
        page.items[0].title = "Changed"
    (sql, bindings, columns), = statements
    assert columns == ("id", "title", "target_concept_id")
    assert " from lesson_plans where lesson_plans.owner_id = " in sql
    assert " order by lesson_plans.id asc limit " in sql
    assert " join " not in sql and " for " not in sql
    assert 2 in bindings.values()


class _CustomInt(int):
    pass


@pytest.mark.parametrize("limit", [0, 501, True, 1.5, "1", None, _CustomInt(1)])
def test_invalid_limit_does_not_query(limit):
    session = Mock(spec=Session)
    with pytest.raises(ValueError, match="^limit must be an integer between 1 and 500$"):
        GraphRepository(session, uuid4()).list_lesson_plans(limit=limit)
    session.execute.assert_not_called()


@pytest.mark.parametrize("cursor", [str(UUID(int=1)), 1, True, []])
def test_invalid_cursor_does_not_query(cursor):
    session = Mock(spec=Session)
    with pytest.raises(ValueError, match="^after_id must be a UUID or None$"):
        GraphRepository(session, uuid4()).list_lesson_plans(after_id=cursor)
    session.execute.assert_not_called()
