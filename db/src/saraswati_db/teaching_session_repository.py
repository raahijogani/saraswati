"""Owner-scoped bounded storage for validated teaching session state."""

from __future__ import annotations

from dataclasses import dataclass
import json
from typing import Any
from uuid import UUID

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from saraswati_db.models import TeachingSession

MAX_STATE_JSON_CHARS = 262_144
MAX_METADATA_JSON_CHARS = 16_384
MAX_VERSION = 1_000_000
_STATUSES = frozenset({"active", "paused", "completed", "cancelled", "failed"})
_STATE_KEYS = frozenset(
    {
        "session_id",
        "owner_id",
        "node_id",
        "concept_key",
        "title",
        "planned_node_sequence",
        "current_node_id",
        "weak_dimension_focus",
        "plan_id",
        "status",
        "turns",
        "max_turns",
        "schema_version",
    }
)
_CHECKPOINT_KEYS = frozenset(
    {
        "checkpoint_id",
        "owner_id",
        "session_id",
        "node_id",
        "concept_key",
        "title",
        "planned_node_sequence",
        "current_node_id",
        "weak_dimension_focus",
        "status",
        "plan_id",
        "turns",
        "max_turns",
        "schema_version",
        "created_at_utc",
    }
)
_FORBIDDEN_KEYS = frozenset(
    {
        "prompt",
        "prompts",
        "token",
        "tokens",
        "api_key",
        "raw_response",
        "source_payload",
        "learner_answer",
        "learner_reasoning",
    }
)
_METADATA_KEYS = frozenset(
    {"assessment", "last_outcome", "last_answered_turn_id", "learner_update"}
)


class TeachingSessionRepositoryError(ValueError):
    """Base repository error with non-sensitive constant messages."""

    def __init__(self) -> None:
        super().__init__("Teaching session storage error")


class TeachingSessionNotFoundError(TeachingSessionRepositoryError):
    def __init__(self) -> None:
        super().__init__()
        self.args = ("Teaching session not found",)


class TeachingSessionConflictError(TeachingSessionRepositoryError):
    def __init__(self) -> None:
        super().__init__()
        self.args = ("Teaching session conflict",)


class TeachingSessionRepositoryValidationError(TeachingSessionRepositoryError):
    pass


@dataclass(frozen=True, slots=True)
class TeachingSessionSnapshot:
    id: UUID
    owner_id: UUID
    plan_id: UUID
    version: int
    status: str
    state_json: str
    checkpoint_data: dict[str, Any] | None
    session_metadata: dict[str, Any]


def _uuid(value: UUID | str) -> UUID:
    try:
        parsed = value if type(value) is UUID else UUID(value)
        if type(value) is str and str(parsed) != value:
            raise ValueError
        return parsed
    except Exception:
        raise TeachingSessionRepositoryValidationError() from None


def _contains_forbidden_key(value: Any) -> bool:
    if isinstance(value, dict):
        return any(
            (isinstance(key, str) and key.lower() in _FORBIDDEN_KEYS)
            or _contains_forbidden_key(item)
            for key, item in value.items()
        )
    if isinstance(value, list):
        return any(_contains_forbidden_key(item) for item in value)
    return False


def _validated_state(
    state_json: Any,
    owner_id: UUID,
    session_id: UUID,
    status: str,
) -> str:
    if type(state_json) is not str or not 1 <= len(state_json) <= MAX_STATE_JSON_CHARS:
        raise TeachingSessionRepositoryValidationError()
    try:
        state = json.loads(state_json)
    except (TypeError, ValueError):
        raise TeachingSessionRepositoryValidationError() from None
    if (
        not isinstance(state, dict)
        or set(state) != _STATE_KEYS
        or state.get("owner_id") != str(owner_id)
        or state.get("session_id") != str(session_id)
        or state.get("status") != status
        or type(state.get("turns")) is not list
        or _contains_forbidden_key(state)
    ):
        raise TeachingSessionRepositoryValidationError()
    if any(
        turn.get("learner_answer") is not None
        or turn.get("learner_reasoning") is not None
        or turn.get("telemetry") is not None
        for turn in state["turns"]
        if isinstance(turn, dict)
    ):
        raise TeachingSessionRepositoryValidationError()
    return state_json


def _validated_checkpoint(
    checkpoint: Any,
    owner_id: UUID,
    session_id: UUID,
) -> dict[str, Any] | None:
    if checkpoint is None:
        return None
    if type(checkpoint) is not dict:
        raise TeachingSessionRepositoryValidationError()
    try:
        encoded = json.dumps(checkpoint, ensure_ascii=True, allow_nan=False)
        data = json.loads(encoded)
    except (TypeError, ValueError):
        raise TeachingSessionRepositoryValidationError() from None
    if (
        len(encoded) > MAX_STATE_JSON_CHARS
        or set(data) != _CHECKPOINT_KEYS
        or data.get("owner_id") != str(owner_id)
        or data.get("session_id") != str(session_id)
        or type(data.get("turns")) is not list
        or _contains_forbidden_key(data)
        or any(
            turn.get("learner_answer") is not None
            or turn.get("learner_reasoning") is not None
            or turn.get("telemetry") is not None
            for turn in data["turns"]
            if isinstance(turn, dict)
        )
    ):
        raise TeachingSessionRepositoryValidationError()
    return data


def _validated_metadata(metadata: Any) -> dict[str, Any]:
    if type(metadata) is not dict or set(metadata) - _METADATA_KEYS:
        raise TeachingSessionRepositoryValidationError()
    try:
        encoded = json.dumps(metadata, ensure_ascii=True, allow_nan=False)
    except (TypeError, ValueError):
        raise TeachingSessionRepositoryValidationError() from None
    if len(encoded) > MAX_METADATA_JSON_CHARS or _contains_forbidden_key(metadata):
        raise TeachingSessionRepositoryValidationError()
    return json.loads(encoded)


class TeachingSessionRepository:
    """Repository whose reads and compare-and-swap updates are owner-scoped."""

    def __init__(self, session: Session, owner_id: UUID | str) -> None:
        self.session = session
        self.owner_id = _uuid(owner_id)

    @staticmethod
    def _snapshot(model: TeachingSession) -> TeachingSessionSnapshot:
        return TeachingSessionSnapshot(
            id=model.id,
            owner_id=model.owner_id,
            plan_id=model.plan_id,
            version=model.version,
            status=model.status,
            state_json=model.state_json,
            checkpoint_data=model.checkpoint_data,
            session_metadata=dict(model.session_metadata),
        )

    def create(
        self,
        *,
        session_id: UUID | str,
        plan_id: UUID | str,
        status: str,
        state_json: str,
        checkpoint_data: dict[str, Any] | None = None,
        session_metadata: dict[str, Any] | None = None,
    ) -> TeachingSessionSnapshot:
        sid = _uuid(session_id)
        pid = _uuid(plan_id)
        if status not in _STATUSES:
            raise TeachingSessionRepositoryValidationError()
        state = _validated_state(state_json, self.owner_id, sid, status)
        checkpoint = _validated_checkpoint(checkpoint_data, self.owner_id, sid)
        metadata = _validated_metadata(
            {} if session_metadata is None else session_metadata
        )
        model = TeachingSession(
            id=sid,
            owner_id=self.owner_id,
            plan_id=pid,
            status=status,
            state_json=state,
            checkpoint_data=checkpoint,
            session_metadata=metadata,
        )
        self.session.add(model)
        self.session.flush()
        return self._snapshot(model)

    def get(self, session_id: UUID | str) -> TeachingSessionSnapshot:
        sid = _uuid(session_id)
        model = self.session.scalar(
            select(TeachingSession).where(
                TeachingSession.owner_id == self.owner_id,
                TeachingSession.id == sid,
            )
        )
        if model is None:
            raise TeachingSessionNotFoundError()
        return self._snapshot(model)

    def update(
        self,
        session_id: UUID | str,
        *,
        expected_version: int,
        status: str,
        state_json: str,
        checkpoint_data: dict[str, Any] | None,
        session_metadata: dict[str, Any],
    ) -> TeachingSessionSnapshot:
        sid = _uuid(session_id)
        if (
            type(expected_version) is not int
            or not 1 <= expected_version < MAX_VERSION
            or status not in _STATUSES
        ):
            raise TeachingSessionRepositoryValidationError()
        state = _validated_state(state_json, self.owner_id, sid, status)
        checkpoint = _validated_checkpoint(checkpoint_data, self.owner_id, sid)
        metadata = _validated_metadata(session_metadata)
        result = self.session.execute(
            update(TeachingSession)
            .where(
                TeachingSession.owner_id == self.owner_id,
                TeachingSession.id == sid,
                TeachingSession.version == expected_version,
            )
            .values(
                version=expected_version + 1,
                status=status,
                state_json=state,
                checkpoint_data=checkpoint,
                session_metadata=metadata,
            )
        )
        if result.rowcount != 1:
            exists = self.session.scalar(
                select(TeachingSession.id).where(
                    TeachingSession.owner_id == self.owner_id,
                    TeachingSession.id == sid,
                )
            )
            if exists is None:
                raise TeachingSessionNotFoundError()
            raise TeachingSessionConflictError()
        self.session.flush()
        return self.get(sid)
