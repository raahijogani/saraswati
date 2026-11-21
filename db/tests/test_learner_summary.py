"""PostgreSQL tests for the selected-concept qualitative projection."""

from dataclasses import FrozenInstanceError
import re
import uuid

import pytest
from sqlalchemy import event, select
from sqlalchemy.orm import Session

from saraswati_db.learner_repository import (
    LearnerDimensionSummary,
    LearnerNotFoundError,
    LearnerQualitativeSummary,
    LearnerRepository,
    LearnerValidationError,
)
from saraswati_db.models import LEARNER_DIMENSIONS, Concept, LearnerState, User


def _concept(session: Session) -> tuple[uuid.UUID, uuid.UUID]:
    owner, cid = uuid.uuid4(), uuid.uuid4()
    session.add(User(id=owner))
    session.flush()
    session.add(Concept(id=cid, owner_id=owner, title="Private title", description="Private concept description"))
    session.flush()
    return owner, cid


def _state(session: Session, owner: uuid.UUID, cid: uuid.UUID, **overrides: object) -> None:
    dimensions: dict[str, object] = {name: {"state": "unknown"} for name in LEARNER_DIMENSIONS}
    dimensions.update(overrides)
    session.add(LearnerState(
        owner_id=owner, concept_id=cid, dimensions=dimensions,
        notes="private notes " * 2048, history=[{"quote": "private history " * 2048}],
    ))
    session.flush()


def test_owned_uninitialized_returns_frozen_ordered_defaults_without_inserting(db_session):
    owner, cid = _concept(db_session)
    repo = LearnerRepository(db_session, owner)
    summary = repo.get_qualitative_summary(cid)
    assert summary == LearnerQualitativeSummary(cid, tuple(
        LearnerDimensionSummary(name, "unknown", None) for name in LEARNER_DIMENSIONS
    ))
    with pytest.raises(FrozenInstanceError):
        summary.dimensions = ()
    with pytest.raises(FrozenInstanceError):
        summary.dimensions[0].state = "assessed"
    assert db_session.scalar(select(LearnerState.id).where(LearnerState.concept_id == cid)) is None
    assert repo.get_qualitative_summary(str(cid)) == summary


def test_missing_and_foreign_are_indistinguishable(db_session):
    owner, _ = _concept(db_session)
    foreign, foreign_cid = _concept(db_session)
    _state(db_session, foreign, foreign_cid)
    _, uninitialized = _concept(db_session)
    repo = LearnerRepository(db_session, owner)
    for unseen in (uuid.uuid4(), foreign_cid, uninitialized):
        with pytest.raises(LearnerNotFoundError, match="^Concept not found$"):
            repo.get_qualitative_summary(unseen)
    for bad in (12345, "not-a-uuid"):
        with pytest.raises(LearnerValidationError):
            repo.get_qualitative_summary(bad)


def test_one_scalar_select_no_implicit_flush_or_unrelated_data(db_session):
    owner, cid = _concept(db_session)
    description = "  Distinguishes <limits>\nby reasoning from examples.  "
    _state(db_session, owner, cid,
        recognition={"state": "assessed", "description": description,
                     "evidence": [{"quote": "private evidence " * 2048}],
                     "confidence": "invalid", "uncertainty": "private uncertainty"},
        conceptual_intuition={"state": "not_applicable", "description": ""},
        formal_derivation={"state": "unknown", "description": None},
        retention={"state": "unknown", "description": "Legacy description"},
    )
    repo = LearnerRepository(db_session, owner)
    with pytest.raises(LearnerValidationError):
        repo.get(cid)  # Full-state validation would inspect the intentionally omitted fields.

    pending = User(id=uuid.uuid4())
    db_session.add(pending)
    connection = db_session.connection()
    statements = []
    widths = []

    def before(_, cursor, statement, parameters, context, executemany):
        statements.append((statement, parameters))

    def after(_, cursor, statement, parameters, context, executemany):
        widths.append(len(cursor.description or ()))

    event.listen(connection, "before_cursor_execute", before)
    event.listen(connection, "after_cursor_execute", after)
    try:
        summary = repo.get_qualitative_summary(cid)
    finally:
        event.remove(connection, "before_cursor_execute", before)
        event.remove(connection, "after_cursor_execute", after)

    assert pending in db_session.new
    assert summary == LearnerQualitativeSummary(cid, (
        LearnerDimensionSummary("recognition", "assessed", description),
        LearnerDimensionSummary("conceptual_intuition", "not_applicable", ""),
        LearnerDimensionSummary("formal_derivation", "unknown", None),
        LearnerDimensionSummary("problem_solving", "unknown", None),
        LearnerDimensionSummary("retention", "unknown", "Legacy description"),
    ))
    assert widths == [12]
    (sql, params), = statements
    sql = " ".join(sql.lower().split())
    projection, join = sql.split(" from ", 1)
    assert projection.startswith("select concepts.id, learner_states.id")
    assert len(re.findall(r"learner_states\.dimensions(?:\[|\s*(?:->|#>))", projection)) == 10
    assert "left outer join learner_states" in join
    assert "learner_states.concept_id = concepts.id" in join
    assert "learner_states.owner_id = concepts.owner_id" in join
    assert not re.search(r"\bfor (?:no key update|key share|update|share)\b", sql)
    assert not re.search(r"\b(?:notes|history|evidence|confidence|uncertainty|title)\b", projection)
    assert "private" not in str(params).lower()


@pytest.mark.parametrize("dimension", [
    None, {}, {"state": None}, {"state": True}, {"state": 2}, {"state": ["assessed"]},
    {"state": "private unknown state"}, {"state": "unknown", "description": {"a": "b"}},
    {"state": "not_applicable", "description": False}, {"state": "assessed"},
    {"state": "assessed", "description": None}, {"state": "assessed", "description": " \t\n"},
])
def test_invalid_projected_fields_are_rejected_without_raw_values(db_session, dimension):
    owner, cid = _concept(db_session)
    _state(db_session, owner, cid, recognition=dimension)
    with pytest.raises(LearnerValidationError, match="^Invalid stored qualitative summary$"):
        LearnerRepository(db_session, owner).get_qualitative_summary(cid)
