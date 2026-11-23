"""PostgreSQL-backed owner-scoped persistence repository for runtime agent state and messages.

Architectural and safety boundaries:
1. Owner-bound caller-transaction repository:
   Callers manage transaction lifecycle (commit, rollback, close). The repository
   flushes to validate state against database constraints, but never commits,
   rolls back, or closes the database session.
2. Complete owner isolation:
   Every query strictly scopes by owner_id. Foreign concepts, jobs, shared states,
   and messages are indistinguishable from nonexistent entities and raise NotFoundError.
3. Optimistic version and concurrency control:
   Node state updates enforce optimistic concurrency checks against an expected
   version. Version mismatches raise StaleWriteConflictError without corrupting state.
4. Pure immutable projections:
   Returns detached frozen AgentSharedStateSnapshot and AgentMessageSnapshot
   instances with zero ORM leakage. Nested structures and history are deepcopied.
5. Finite closed roles and lifecycle states:
   Roles: planner, prober, teacher, assessor.
   Message statuses: pending, unread, read, acknowledged, archived.
   Observation types: observation, misconception, prerequisite_gap, mastery_signal,
   reasoning_summary, recommendation.
6. Secret, prompt, and learner blob protection:
   Does not store prompts, bearer/session tokens, provider credentials,
   raw error tracebacks, full sessions, or learner blobs.
7. Hostile error and datetime sanitization:
   Exceptions use constant sanitized error messages that never reflect untrusted
   input or canary tokens. Timezones are safely normalized without leaking
   hostile callback exceptions.
"""

from __future__ import annotations

import copy
from dataclasses import dataclass
from datetime import datetime, timezone
import json
import math
import re
from typing import Any, Final, Optional, Sequence
from uuid import UUID

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from saraswati_db.models import (
    AgentJob,
    AgentMessage,
    AgentMessageStatus,
    AgentRole,
    AgentSharedState,
    Concept,
)

__all__ = [
    "AgentMessageNotFoundError",
    "AgentMessageSnapshot",
    "AgentMessageStatus",
    "AgentObservationSnapshot",
    "AgentRole",
    "AgentSharedStateNotFoundError",
    "AgentSharedStateRepository",
    "AgentSharedStateRepositoryError",
    "AgentSharedStateSnapshot",
    "AgentSharedStateValidationError",
    "DEFAULT_LIST_LIMIT",
    "ERROR_CONCEPT_NOT_FOUND",
    "ERROR_FORBIDDEN_CONTENT",
    "ERROR_INVALID_CONCEPT_ID",
    "ERROR_INVALID_JOB_ID",
    "ERROR_INVALID_LIMIT",
    "ERROR_INVALID_MESSAGE_ID",
    "ERROR_INVALID_MESSAGE_TYPE",
    "ERROR_INVALID_METADATA",
    "ERROR_INVALID_OBSERVATION_TYPE",
    "ERROR_INVALID_OWNER_ID",
    "ERROR_INVALID_PAYLOAD",
    "ERROR_INVALID_RECIPIENT",
    "ERROR_INVALID_ROLE",
    "ERROR_INVALID_STATE_ID",
    "ERROR_INVALID_STATE_KEY",
    "ERROR_INVALID_STATUS",
    "ERROR_INVALID_SUMMARY",
    "ERROR_INVALID_TIMESTAMP",
    "ERROR_INVALID_VERSION",
    "ERROR_JOB_NOT_FOUND",
    "ERROR_MESSAGE_NOT_FOUND",
    "ERROR_STALE_WRITE_CONFLICT",
    "ERROR_STATE_NOT_FOUND",
    "MAX_HISTORY_ENTRIES",
    "MAX_LIST_LIMIT",
    "MAX_PAYLOAD_SIZE_BYTES",
    "MAX_STATE_KEY_LEN",
    "MAX_STRING_LEN",
    "MAX_SUMMARY_LEN",
    "StaleWriteConflictError",
    "VALID_MESSAGE_STATUSES",
    "VALID_MESSAGE_TYPES",
    "VALID_OBSERVATION_TYPES",
    "VALID_RECIPIENT_ROLES",
    "VALID_ROLES",
]

# =============================================================================
# Closed Finite Sets and Boundaries
# =============================================================================

VALID_ROLES: Final[frozenset[str]] = frozenset(r.value for r in AgentRole)
VALID_RECIPIENT_ROLES: Final[frozenset[str]] = frozenset(r.value for r in AgentRole) | {"all"}
VALID_MESSAGE_STATUSES: Final[frozenset[str]] = frozenset(s.value for s in AgentMessageStatus)

VALID_OBSERVATION_TYPES: Final[frozenset[str]] = frozenset(
    {
        "observation",
        "misconception",
        "prerequisite_gap",
        "mastery_signal",
        "reasoning_summary",
        "recommendation",
    }
)

VALID_MESSAGE_TYPES: Final[frozenset[str]] = frozenset(
    {
        "observation",
        "query",
        "response",
        "handoff",
        "coordination",
    }
)

# Limits
MAX_SUMMARY_LEN: Final[int] = 1024
MAX_STATE_KEY_LEN: Final[int] = 64
MAX_HISTORY_ENTRIES: Final[int] = 50
DEFAULT_LIST_LIMIT: Final[int] = 50
MAX_LIST_LIMIT: Final[int] = 500
MAX_PAYLOAD_SIZE_BYTES: Final[int] = 65536
MAX_STRING_LEN: Final[int] = 4096
MIN_VERSION: Final[int] = 1
MAX_VERSION: Final[int] = 1000000

# Patterns
_STATE_KEY_REGEX: Final[re.Pattern[str]] = re.compile(r"^[a-z0-9_.-]{1,64}$")
_BEARER_TOKEN_REGEX: Final[re.Pattern[str]] = re.compile(r"(?i)\bbearer\s+[a-z0-9_.-]+")
_JWT_PATTERN_REGEX: Final[re.Pattern[str]] = re.compile(
    r"eyJ[a-zA-Z0-9_-]{10,}\.eyJ[a-zA-Z0-9_-]{10,}"
)

# Forbidden metadata / payload keys preventing leak of prompts, secrets, and raw blobs
FORBIDDEN_EXACT_KEYS: Final[frozenset[str]] = frozenset(
    {
        "prompt",
        "prompts",
        "system_prompt",
        "user_prompt",
        "token",
        "tokens",
        "bearer",
        "bearer_token",
        "session_token",
        "auth_token",
        "access_token",
        "api_key",
        "password",
        "secret",
        "credentials",
        "credential",
        "raw_error",
        "traceback",
        "stack_trace",
        "exception",
        "learner_payload",
        "learner_state",
        "learner_blob",
        "payload",
        "raw_provider_output",
        "provider_output",
    }
)

FORBIDDEN_KEY_SUBSTRINGS: Final[tuple[str, ...]] = (
    "prompt",
    "credential",
    "bearer",
    "secret",
)

FORBIDDEN_KEY_SUFFIXES: Final[tuple[str, ...]] = (
    "_token",
    "_secret",
    "_password",
    "_key",
)

# Constant, sanitized error messages
ERROR_STATE_NOT_FOUND: Final[str] = "Agent shared state not found"
ERROR_MESSAGE_NOT_FOUND: Final[str] = "Agent message not found"
ERROR_JOB_NOT_FOUND: Final[str] = "Agent job not found"
ERROR_CONCEPT_NOT_FOUND: Final[str] = "Concept not found"
ERROR_STALE_WRITE_CONFLICT: Final[str] = "Stale write conflict on agent shared state"
ERROR_INVALID_OWNER_ID: Final[str] = "Invalid owner id"
ERROR_INVALID_JOB_ID: Final[str] = "Invalid job id"
ERROR_INVALID_CONCEPT_ID: Final[str] = "Invalid concept id"
ERROR_INVALID_STATE_ID: Final[str] = "Invalid state id"
ERROR_INVALID_MESSAGE_ID: Final[str] = "Invalid message id"
ERROR_INVALID_ROLE: Final[str] = "Invalid role"
ERROR_INVALID_RECIPIENT: Final[str] = "Message must specify at least one recipient role or job id"
ERROR_INVALID_STATUS: Final[str] = "Invalid status"
ERROR_INVALID_VERSION: Final[str] = "Invalid version"
ERROR_INVALID_OBSERVATION_TYPE: Final[str] = "Invalid observation type"
ERROR_INVALID_MESSAGE_TYPE: Final[str] = "Invalid message type"
ERROR_INVALID_SUMMARY: Final[str] = "Invalid summary"
ERROR_INVALID_STATE_KEY: Final[str] = "Invalid state key"
ERROR_INVALID_PAYLOAD: Final[str] = "Invalid payload"
ERROR_INVALID_METADATA: Final[str] = "Invalid metadata"
ERROR_INVALID_LIMIT: Final[str] = "limit must be an integer between 1 and 500"
ERROR_INVALID_TIMESTAMP: Final[str] = "Invalid timezone-aware datetime"
ERROR_FORBIDDEN_CONTENT: Final[str] = "Forbidden content detected in payload or metadata"


# =============================================================================
# Exceptions
# =============================================================================

class AgentSharedStateRepositoryError(ValueError):
    """Base exception for all agent shared state repository errors."""


class AgentSharedStateNotFoundError(AgentSharedStateRepositoryError):
    """Raised when an agent shared state or referenced entity is not found."""

    _MESSAGE: Final[str] = ERROR_STATE_NOT_FOUND

    def __init__(self, message: str = ERROR_STATE_NOT_FOUND, *args: object, **kwargs: object) -> None:
        super().__init__(self._MESSAGE)

    def __str__(self) -> str:
        return self._MESSAGE

    def __repr__(self) -> str:
        return f"{self.__class__.__name__}({self._MESSAGE!r})"


class AgentMessageNotFoundError(AgentSharedStateRepositoryError):
    """Raised when an agent message is not found."""

    _MESSAGE: Final[str] = ERROR_MESSAGE_NOT_FOUND

    def __init__(self, message: str = ERROR_MESSAGE_NOT_FOUND, *args: object, **kwargs: object) -> None:
        super().__init__(self._MESSAGE)

    def __str__(self) -> str:
        return self._MESSAGE

    def __repr__(self) -> str:
        return f"{self.__class__.__name__}({self._MESSAGE!r})"


class StaleWriteConflictError(AgentSharedStateRepositoryError):
    """Raised when an optimistic concurrency version check fails."""

    _MESSAGE: Final[str] = ERROR_STALE_WRITE_CONFLICT

    def __init__(self, message: str = ERROR_STALE_WRITE_CONFLICT, *args: object, **kwargs: object) -> None:
        super().__init__(self._MESSAGE)

    def __str__(self) -> str:
        return self._MESSAGE

    def __repr__(self) -> str:
        return f"{self.__class__.__name__}({self._MESSAGE!r})"


class AgentSharedStateValidationError(AgentSharedStateRepositoryError):
    """Raised when input parameters violate types, bounds, or security rules."""

    _ALLOWED_MESSAGES: Final[frozenset[str]] = frozenset(
        {
            ERROR_INVALID_OWNER_ID,
            ERROR_INVALID_JOB_ID,
            ERROR_INVALID_CONCEPT_ID,
            ERROR_INVALID_STATE_ID,
            ERROR_INVALID_MESSAGE_ID,
            ERROR_INVALID_ROLE,
            ERROR_INVALID_RECIPIENT,
            ERROR_INVALID_STATUS,
            ERROR_INVALID_VERSION,
            ERROR_INVALID_OBSERVATION_TYPE,
            ERROR_INVALID_MESSAGE_TYPE,
            ERROR_INVALID_SUMMARY,
            ERROR_INVALID_STATE_KEY,
            ERROR_INVALID_PAYLOAD,
            ERROR_INVALID_METADATA,
            ERROR_INVALID_LIMIT,
            ERROR_INVALID_TIMESTAMP,
            ERROR_FORBIDDEN_CONTENT,
            ERROR_CONCEPT_NOT_FOUND,
            ERROR_JOB_NOT_FOUND,
            ERROR_STATE_NOT_FOUND,
            ERROR_MESSAGE_NOT_FOUND,
        }
    )
    _DEFAULT_MESSAGE: Final[str] = "Invalid agent shared state parameter"

    def __init__(self, message: str = "Invalid agent shared state parameter", *args: object, **kwargs: object) -> None:
        if type(message) is str and message in self._ALLOWED_MESSAGES:
            self._msg = message
        else:
            self._msg = self._DEFAULT_MESSAGE
        super().__init__(self._msg)

    def __str__(self) -> str:
        return self._msg

    def __repr__(self) -> str:
        return f"{self.__class__.__name__}({self._msg!r})"


# =============================================================================
# Projections / Dataclasses
# =============================================================================

@dataclass(frozen=True, slots=True)
class AgentObservationSnapshot:
    """Detached immutable projection of a historical agent node observation."""

    version: int
    job_id: UUID
    observation_type: str
    summary: str
    state_reference: dict[str, Any]
    recorded_at: datetime


@dataclass(frozen=True, slots=True)
class AgentSharedStateSnapshot:
    """Detached, immutable projection of an AgentSharedState record."""

    id: UUID
    owner_id: UUID
    concept_id: UUID
    job_id: UUID
    state_key: str
    version: int
    observation_type: str
    summary: str
    state_reference: dict[str, Any]
    metadata: Optional[dict[str, Any]]
    history: tuple[AgentObservationSnapshot, ...]
    created_at: datetime
    updated_at: datetime

    @property
    def observation(self) -> str:
        """Alias for summary."""
        return self.summary


@dataclass(frozen=True, slots=True)
class AgentMessageSnapshot:
    """Detached, immutable projection of an AgentMessage record."""

    id: UUID
    owner_id: UUID
    sender_job_id: UUID
    sender_role: str
    recipient_role: Optional[str]
    recipient_job_id: Optional[UUID]
    concept_id: Optional[UUID]
    state_id: Optional[UUID]
    message_type: str
    status: str
    summary: str
    payload: dict[str, Any]
    metadata: Optional[dict[str, Any]]
    created_at: datetime
    updated_at: datetime

    @property
    def content(self) -> str:
        """Alias for summary."""
        return self.summary

    @property
    def is_read(self) -> bool:
        """Helper checking if message has been read or acknowledged."""
        return self.status in {"read", "acknowledged", "archived"}


# =============================================================================
# Input Validation Helpers
# =============================================================================

def _validate_uuid(val: Any, error_msg: str) -> UUID:
    """Validate exact UUID instance or strict 36-char hyphenated UUID string."""
    if isinstance(val, bool):
        raise AgentSharedStateValidationError(error_msg)
    if isinstance(val, UUID):
        return val
    if isinstance(val, str):
        try:
            parsed = UUID(val)
            if str(parsed) != val.lower():
                raise AgentSharedStateValidationError(error_msg)
            return parsed
        except (ValueError, TypeError, AttributeError):
            raise AgentSharedStateValidationError(error_msg) from None
    raise AgentSharedStateValidationError(error_msg)


def _validate_exact_int(val: Any, min_val: int, max_val: int, error_msg: str) -> int:
    """Validate exact builtin int within inclusive bounds (rejecting bool)."""
    if type(val) is not int or isinstance(val, bool):
        raise AgentSharedStateValidationError(error_msg)
    if not (min_val <= val <= max_val):
        raise AgentSharedStateValidationError(error_msg)
    return val


def _validate_tz_datetime(val: Any) -> datetime:
    """Validate optional timezone-aware datetime instance, converted to UTC.

    Traps hostile tzinfo callbacks and never reflects sensitive exception text.
    """
    if val is None:
        raise AgentSharedStateValidationError(ERROR_INVALID_TIMESTAMP)
    if not isinstance(val, datetime):
        raise AgentSharedStateValidationError(ERROR_INVALID_TIMESTAMP)
    try:
        offset = val.tzinfo.utcoffset(val) if val.tzinfo is not None else None
    except Exception:
        raise AgentSharedStateValidationError(ERROR_INVALID_TIMESTAMP) from None
    if offset is None:
        raise AgentSharedStateValidationError(ERROR_INVALID_TIMESTAMP)
    try:
        return (val.replace(tzinfo=None) - offset).replace(tzinfo=timezone.utc, fold=0)
    except Exception:
        raise AgentSharedStateValidationError(ERROR_INVALID_TIMESTAMP) from None


def _validate_summary(summary: Any) -> str:
    """Validate summary text against length and control characters."""
    if type(summary) is not str or isinstance(summary, bool):
        raise AgentSharedStateValidationError(ERROR_INVALID_SUMMARY)
    stripped = summary.strip()
    if not stripped or len(summary) > MAX_SUMMARY_LEN:
        raise AgentSharedStateValidationError(ERROR_INVALID_SUMMARY)
    if _BEARER_TOKEN_REGEX.search(summary) or _JWT_PATTERN_REGEX.search(summary):
        raise AgentSharedStateValidationError(ERROR_FORBIDDEN_CONTENT)
    if "-----BEGIN " in summary or "Traceback (most recent call last):" in summary:
        raise AgentSharedStateValidationError(ERROR_FORBIDDEN_CONTENT)
    return summary


def _validate_state_key(key: Any) -> str:
    """Validate state_key string against length and format regex."""
    if type(key) is not str or isinstance(key, bool):
        raise AgentSharedStateValidationError(ERROR_INVALID_STATE_KEY)
    if not key or len(key) > MAX_STATE_KEY_LEN:
        raise AgentSharedStateValidationError(ERROR_INVALID_STATE_KEY)
    if not _STATE_KEY_REGEX.fullmatch(key):
        raise AgentSharedStateValidationError(ERROR_INVALID_STATE_KEY)
    return key


def _validate_dict_entry_key(key: Any, error_msg: str) -> None:
    """Validate key name in payload or metadata against forbidden security patterns."""
    if type(key) is not str or isinstance(key, bool) or not key:
        raise AgentSharedStateValidationError(error_msg)
    if len(key) > 64:
        raise AgentSharedStateValidationError(error_msg)
    k_lower = key.lower()
    if k_lower in FORBIDDEN_EXACT_KEYS:
        raise AgentSharedStateValidationError(ERROR_FORBIDDEN_CONTENT)
    for sub in FORBIDDEN_KEY_SUBSTRINGS:
        if sub in k_lower:
            raise AgentSharedStateValidationError(ERROR_FORBIDDEN_CONTENT)
    for suffix in FORBIDDEN_KEY_SUFFIXES:
        if k_lower.endswith(suffix):
            raise AgentSharedStateValidationError(ERROR_FORBIDDEN_CONTENT)


def _validate_dict_entry_value(val: Any, error_msg: str) -> None:
    """Validate value in payload or metadata against security patterns and nesting."""
    if val is None or isinstance(val, (bool, int)):
        return
    if isinstance(val, float):
        if math.isnan(val) or math.isinf(val):
            raise AgentSharedStateValidationError(error_msg)
        return
    if isinstance(val, str):
        if len(val) > MAX_STRING_LEN:
            raise AgentSharedStateValidationError(error_msg)
        if _BEARER_TOKEN_REGEX.search(val) or _JWT_PATTERN_REGEX.search(val):
            raise AgentSharedStateValidationError(ERROR_FORBIDDEN_CONTENT)
        if "-----BEGIN " in val or "Traceback (most recent call last):" in val:
            raise AgentSharedStateValidationError(ERROR_FORBIDDEN_CONTENT)
        return
    if isinstance(val, list):
        for item in val:
            _validate_dict_entry_value(item, error_msg)
        return
    if isinstance(val, dict):
        for k, v in val.items():
            _validate_dict_entry_key(k, error_msg)
            _validate_dict_entry_value(v, error_msg)
        return
    raise AgentSharedStateValidationError(error_msg)


def _validate_json_dict(d: Any, error_msg: str) -> Optional[dict[str, Any]]:
    """Validate JSON dictionary structure, bounding size and preventing leaks."""
    if d is None:
        return None
    if type(d) is not dict or isinstance(d, bool):
        raise AgentSharedStateValidationError(error_msg)
    try:
        serialized = json.dumps(d)
    except (TypeError, ValueError):
        raise AgentSharedStateValidationError(error_msg) from None

    if len(serialized.encode("utf-8")) > MAX_PAYLOAD_SIZE_BYTES:
        raise AgentSharedStateValidationError(error_msg)

    for k, v in d.items():
        _validate_dict_entry_key(k, error_msg)
        _validate_dict_entry_value(v, error_msg)

    return copy.deepcopy(d)


# =============================================================================
# Repository
# =============================================================================

class AgentSharedStateRepository:
    """PostgreSQL-backed repository for owner-scoped shared agent state and messages."""

    def __init__(self, session: Session, owner_id: UUID | str) -> None:
        self._session = session
        self._owner_id = _validate_uuid(owner_id, ERROR_INVALID_OWNER_ID)

    @property
    def owner_id(self) -> UUID:
        return self._owner_id

    # -------------------------------------------------------------------------
    # Node State / Qualitative Observations
    # -------------------------------------------------------------------------

    def set_node_state(
        self,
        concept_id: UUID | str,
        job_id: UUID | str,
        *,
        summary: str,
        observation_type: str = "observation",
        state_reference: Optional[dict[str, Any]] = None,
        metadata: Optional[dict[str, Any]] = None,
        expected_version: Optional[int] = None,
        state_key: str = "default",
        created_at: Optional[datetime] = None,
    ) -> AgentSharedStateSnapshot:
        """Create or update shared state for a concept node with optimistic concurrency checks."""
        valid_concept_id = _validate_uuid(concept_id, ERROR_INVALID_CONCEPT_ID)
        valid_job_id = _validate_uuid(job_id, ERROR_INVALID_JOB_ID)
        valid_summary = _validate_summary(summary)
        valid_state_key = _validate_state_key(state_key)

        if type(observation_type) is not str or observation_type not in VALID_OBSERVATION_TYPES:
            raise AgentSharedStateValidationError(ERROR_INVALID_OBSERVATION_TYPE)

        if expected_version is not None:
            _validate_exact_int(expected_version, 0, MAX_VERSION, ERROR_INVALID_VERSION)

        valid_state_ref = _validate_json_dict(state_reference or {}, ERROR_INVALID_PAYLOAD) or {}
        valid_metadata = _validate_json_dict(metadata, ERROR_INVALID_METADATA)

        now_utc = _validate_tz_datetime(created_at) if created_at is not None else datetime.now(timezone.utc)

        # 1. Verify concept ownership
        concept = self._session.execute(
            select(Concept.id).where(
                Concept.owner_id == self._owner_id,
                Concept.id == valid_concept_id,
            )
        ).scalar_one_or_none()
        if not concept:
            raise AgentSharedStateNotFoundError(ERROR_CONCEPT_NOT_FOUND)

        # 2. Verify job ownership
        job = self._session.execute(
            select(AgentJob.id).where(
                AgentJob.owner_id == self._owner_id,
                AgentJob.id == valid_job_id,
            )
        ).scalar_one_or_none()
        if not job:
            raise AgentSharedStateNotFoundError(ERROR_JOB_NOT_FOUND)

        # 3. Lookup existing shared state row
        existing = self._session.execute(
            select(AgentSharedState).where(
                AgentSharedState.owner_id == self._owner_id,
                AgentSharedState.concept_id == valid_concept_id,
                AgentSharedState.state_key == valid_state_key,
            )
        ).scalar_one_or_none()

        if existing is None:
            # Creation path
            if expected_version is not None and expected_version != 0:
                raise StaleWriteConflictError(ERROR_STALE_WRITE_CONFLICT)

            state = AgentSharedState(
                owner_id=self._owner_id,
                concept_id=valid_concept_id,
                job_id=valid_job_id,
                state_key=valid_state_key,
                version=1,
                observation_type=observation_type,
                summary=valid_summary,
                state_reference=valid_state_ref,
                state_metadata=valid_metadata,
                history=[],
                created_at=now_utc,
                updated_at=now_utc,
            )
            self._session.add(state)
            self._session.flush()
            return self._to_state_snapshot(state)

        # Update path
        if expected_version is not None and existing.version != expected_version:
            raise StaleWriteConflictError(ERROR_STALE_WRITE_CONFLICT)

        # Record history entry snapshot of the prior state
        history_entry = {
            "version": existing.version,
            "job_id": str(existing.job_id),
            "observation_type": existing.observation_type,
            "summary": existing.summary,
            "state_reference": copy.deepcopy(existing.state_reference),
            "recorded_at": existing.updated_at.isoformat(),
        }

        current_history = list(existing.history) if isinstance(existing.history, list) else []
        current_history.append(history_entry)
        if len(current_history) > MAX_HISTORY_ENTRIES:
            current_history = current_history[-MAX_HISTORY_ENTRIES:]

        existing.history = current_history
        existing.version += 1
        existing.job_id = valid_job_id
        existing.observation_type = observation_type
        existing.summary = valid_summary
        existing.state_reference = valid_state_ref
        existing.state_metadata = valid_metadata
        existing.updated_at = now_utc

        self._session.flush()
        return self._to_state_snapshot(existing)

    def record_observation(
        self,
        concept_id: UUID | str,
        job_id: UUID | str,
        *,
        summary: str,
        observation_type: str = "observation",
        state_reference: Optional[dict[str, Any]] = None,
        metadata: Optional[dict[str, Any]] = None,
        expected_version: Optional[int] = None,
        state_key: str = "default",
        created_at: Optional[datetime] = None,
    ) -> AgentSharedStateSnapshot:
        """Alias for set_node_state."""
        return self.set_node_state(
            concept_id=concept_id,
            job_id=job_id,
            summary=summary,
            observation_type=observation_type,
            state_reference=state_reference,
            metadata=metadata,
            expected_version=expected_version,
            state_key=state_key,
            created_at=created_at,
        )

    def get_node_state(
        self,
        concept_id: UUID | str,
        state_key: str = "default",
    ) -> AgentSharedStateSnapshot:
        """Retrieve shared state for a concept node."""
        valid_concept_id = _validate_uuid(concept_id, ERROR_INVALID_CONCEPT_ID)
        valid_state_key = _validate_state_key(state_key)

        state = self._session.execute(
            select(AgentSharedState).where(
                AgentSharedState.owner_id == self._owner_id,
                AgentSharedState.concept_id == valid_concept_id,
                AgentSharedState.state_key == valid_state_key,
            )
        ).scalar_one_or_none()

        if not state:
            raise AgentSharedStateNotFoundError(ERROR_STATE_NOT_FOUND)

        return self._to_state_snapshot(state)

    def get_node_state_by_id(self, state_id: UUID | str) -> AgentSharedStateSnapshot:
        """Retrieve shared state record by primary key."""
        valid_state_id = _validate_uuid(state_id, ERROR_INVALID_STATE_ID)

        state = self._session.execute(
            select(AgentSharedState).where(
                AgentSharedState.owner_id == self._owner_id,
                AgentSharedState.id == valid_state_id,
            )
        ).scalar_one_or_none()

        if not state:
            raise AgentSharedStateNotFoundError(ERROR_STATE_NOT_FOUND)

        return self._to_state_snapshot(state)

    def list_node_states(
        self,
        *,
        concept_id: Optional[UUID | str] = None,
        job_id: Optional[UUID | str] = None,
        limit: int = DEFAULT_LIST_LIMIT,
    ) -> list[AgentSharedStateSnapshot]:
        """List shared states for the owner, with optional filters and bounded limit."""
        valid_limit = _validate_exact_int(limit, 1, MAX_LIST_LIMIT, ERROR_INVALID_LIMIT)

        query = select(AgentSharedState).where(AgentSharedState.owner_id == self._owner_id)

        if concept_id is not None:
            valid_c = _validate_uuid(concept_id, ERROR_INVALID_CONCEPT_ID)
            query = query.where(AgentSharedState.concept_id == valid_c)

        if job_id is not None:
            valid_j = _validate_uuid(job_id, ERROR_INVALID_JOB_ID)
            query = query.where(AgentSharedState.job_id == valid_j)

        query = query.order_by(AgentSharedState.updated_at.desc(), AgentSharedState.id.asc()).limit(valid_limit)

        records = self._session.execute(query).scalars().all()
        return [self._to_state_snapshot(r) for r in records]

    def get_observation_history(
        self,
        concept_id: UUID | str,
        state_key: str = "default",
        limit: int = DEFAULT_LIST_LIMIT,
    ) -> list[AgentObservationSnapshot]:
        """Retrieve observation history for a node state, bounded by limit."""
        valid_limit = _validate_exact_int(limit, 1, MAX_LIST_LIMIT, ERROR_INVALID_LIMIT)
        state_snap = self.get_node_state(concept_id, state_key=state_key)
        return list(state_snap.history[-valid_limit:])

    # -------------------------------------------------------------------------
    # Inter-Agent Messages
    # -------------------------------------------------------------------------

    def send_message(
        self,
        sender_job_id: UUID | str,
        sender_role: str,
        *,
        summary: str,
        recipient_role: Optional[str] = None,
        recipient_job_id: Optional[UUID | str] = None,
        concept_id: Optional[UUID | str] = None,
        state_id: Optional[UUID | str] = None,
        message_type: str = "observation",
        payload: Optional[dict[str, Any]] = None,
        metadata: Optional[dict[str, Any]] = None,
        message_id: Optional[UUID | str] = None,
        created_at: Optional[datetime] = None,
    ) -> AgentMessageSnapshot:
        """Persist a bounded inter-agent communication message."""
        valid_sender_job_id = _validate_uuid(sender_job_id, ERROR_INVALID_JOB_ID)

        if type(sender_role) is not str or sender_role not in VALID_ROLES:
            raise AgentSharedStateValidationError(ERROR_INVALID_ROLE)

        if recipient_role is None and recipient_job_id is None:
            raise AgentSharedStateValidationError(ERROR_INVALID_RECIPIENT)

        valid_recipient_role: Optional[str] = None
        if recipient_role is not None:
            if type(recipient_role) is not str or recipient_role not in VALID_RECIPIENT_ROLES:
                raise AgentSharedStateValidationError(ERROR_INVALID_ROLE)
            valid_recipient_role = recipient_role

        valid_recipient_job_id: Optional[UUID] = None
        if recipient_job_id is not None:
            valid_recipient_job_id = _validate_uuid(recipient_job_id, ERROR_INVALID_JOB_ID)

        valid_concept_id: Optional[UUID] = None
        if concept_id is not None:
            valid_concept_id = _validate_uuid(concept_id, ERROR_INVALID_CONCEPT_ID)

        valid_state_id: Optional[UUID] = None
        if state_id is not None:
            valid_state_id = _validate_uuid(state_id, ERROR_INVALID_STATE_ID)

        valid_summary = _validate_summary(summary)

        if type(message_type) is not str or message_type not in VALID_MESSAGE_TYPES:
            raise AgentSharedStateValidationError(ERROR_INVALID_MESSAGE_TYPE)

        valid_payload = _validate_json_dict(payload or {}, ERROR_INVALID_PAYLOAD) or {}
        valid_metadata = _validate_json_dict(metadata, ERROR_INVALID_METADATA)

        valid_msg_id = _validate_uuid(message_id, ERROR_INVALID_MESSAGE_ID) if message_id is not None else None
        now_utc = _validate_tz_datetime(created_at) if created_at is not None else datetime.now(timezone.utc)

        # Verify sender job exists and is owned by caller
        sender_job = self._session.execute(
            select(AgentJob).where(
                AgentJob.owner_id == self._owner_id,
                AgentJob.id == valid_sender_job_id,
            )
        ).scalar_one_or_none()
        if not sender_job:
            raise AgentSharedStateNotFoundError(ERROR_JOB_NOT_FOUND)
        if sender_job.role != sender_role:
            raise AgentSharedStateValidationError(ERROR_INVALID_ROLE)

        # Verify recipient job if supplied
        if valid_recipient_job_id is not None:
            recip_job = self._session.execute(
                select(AgentJob.id).where(
                    AgentJob.owner_id == self._owner_id,
                    AgentJob.id == valid_recipient_job_id,
                )
            ).scalar_one_or_none()
            if not recip_job:
                raise AgentSharedStateNotFoundError(ERROR_JOB_NOT_FOUND)

        # Verify concept if supplied
        if valid_concept_id is not None:
            concept = self._session.execute(
                select(Concept.id).where(
                    Concept.owner_id == self._owner_id,
                    Concept.id == valid_concept_id,
                )
            ).scalar_one_or_none()
            if not concept:
                raise AgentSharedStateNotFoundError(ERROR_CONCEPT_NOT_FOUND)

        # Verify state if supplied
        if valid_state_id is not None:
            state = self._session.execute(
                select(AgentSharedState.id).where(
                    AgentSharedState.owner_id == self._owner_id,
                    AgentSharedState.id == valid_state_id,
                )
            ).scalar_one_or_none()
            if not state:
                raise AgentSharedStateNotFoundError(ERROR_STATE_NOT_FOUND)

        message_kwargs: dict[str, Any] = {
            "owner_id": self._owner_id,
            "sender_job_id": valid_sender_job_id,
            "sender_role": sender_role,
            "recipient_role": valid_recipient_role,
            "recipient_job_id": valid_recipient_job_id,
            "concept_id": valid_concept_id,
            "state_id": valid_state_id,
            "message_type": message_type,
            "status": AgentMessageStatus.UNREAD.value,
            "summary": valid_summary,
            "payload": valid_payload,
            "message_metadata": valid_metadata,
            "created_at": now_utc,
            "updated_at": now_utc,
        }
        if valid_msg_id is not None:
            message_kwargs["id"] = valid_msg_id

        msg = AgentMessage(**message_kwargs)
        self._session.add(msg)
        self._session.flush()
        return self._to_message_snapshot(msg)

    def get_message(self, message_id: UUID | str) -> AgentMessageSnapshot:
        """Retrieve a specific agent message."""
        valid_id = _validate_uuid(message_id, ERROR_INVALID_MESSAGE_ID)

        msg = self._session.execute(
            select(AgentMessage).where(
                AgentMessage.owner_id == self._owner_id,
                AgentMessage.id == valid_id,
            )
        ).scalar_one_or_none()

        if not msg:
            raise AgentMessageNotFoundError(ERROR_MESSAGE_NOT_FOUND)

        return self._to_message_snapshot(msg)

    def update_message_status(
        self,
        message_id: UUID | str,
        status: str,
        *,
        updated_at: Optional[datetime] = None,
    ) -> AgentMessageSnapshot:
        """Update lifecycle status of an owned agent message."""
        valid_id = _validate_uuid(message_id, ERROR_INVALID_MESSAGE_ID)

        if type(status) is not str or status not in VALID_MESSAGE_STATUSES:
            raise AgentSharedStateValidationError(ERROR_INVALID_STATUS)

        msg = self._session.execute(
            select(AgentMessage).where(
                AgentMessage.owner_id == self._owner_id,
                AgentMessage.id == valid_id,
            )
        ).scalar_one_or_none()

        if not msg:
            raise AgentMessageNotFoundError(ERROR_MESSAGE_NOT_FOUND)

        now_utc = _validate_tz_datetime(updated_at) if updated_at is not None else datetime.now(timezone.utc)
        msg.status = status
        msg.updated_at = now_utc

        self._session.flush()
        return self._to_message_snapshot(msg)

    def list_messages(
        self,
        *,
        recipient_role: Optional[str] = None,
        recipient_job_id: Optional[UUID | str] = None,
        sender_job_id: Optional[UUID | str] = None,
        concept_id: Optional[UUID | str] = None,
        status: Optional[str] = None,
        limit: int = DEFAULT_LIST_LIMIT,
    ) -> list[AgentMessageSnapshot]:
        """List messages for owner with optional recipient, sender, concept, or status filters."""
        valid_limit = _validate_exact_int(limit, 1, MAX_LIST_LIMIT, ERROR_INVALID_LIMIT)

        query = select(AgentMessage).where(AgentMessage.owner_id == self._owner_id)

        if recipient_role is not None:
            if type(recipient_role) is not str or recipient_role not in VALID_RECIPIENT_ROLES:
                raise AgentSharedStateValidationError(ERROR_INVALID_ROLE)
            # Match specific recipient role or broadcast 'all'
            query = query.where(
                or_(
                    AgentMessage.recipient_role == recipient_role,
                    AgentMessage.recipient_role == "all",
                )
            )

        if recipient_job_id is not None:
            valid_r_job = _validate_uuid(recipient_job_id, ERROR_INVALID_JOB_ID)
            query = query.where(AgentMessage.recipient_job_id == valid_r_job)

        if sender_job_id is not None:
            valid_s_job = _validate_uuid(sender_job_id, ERROR_INVALID_JOB_ID)
            query = query.where(AgentMessage.sender_job_id == valid_s_job)

        if concept_id is not None:
            valid_c = _validate_uuid(concept_id, ERROR_INVALID_CONCEPT_ID)
            query = query.where(AgentMessage.concept_id == valid_c)

        if status is not None:
            if type(status) is not str or status not in VALID_MESSAGE_STATUSES:
                raise AgentSharedStateValidationError(ERROR_INVALID_STATUS)
            query = query.where(AgentMessage.status == status)

        query = query.order_by(AgentMessage.created_at.asc(), AgentMessage.id.asc()).limit(valid_limit)

        records = self._session.execute(query).scalars().all()
        return [self._to_message_snapshot(r) for r in records]

    def get_message_history(
        self,
        *,
        concept_id: Optional[UUID | str] = None,
        job_id: Optional[UUID | str] = None,
        limit: int = DEFAULT_LIST_LIMIT,
    ) -> list[AgentMessageSnapshot]:
        """Retrieve bounded message history for a concept or job."""
        return self.list_messages(
            concept_id=concept_id,
            recipient_job_id=job_id,
            limit=limit,
        )

    # -------------------------------------------------------------------------
    # Internal Projections
    # -------------------------------------------------------------------------

    def _to_state_snapshot(self, model: AgentSharedState) -> AgentSharedStateSnapshot:
        obs_snapshots: list[AgentObservationSnapshot] = []
        if isinstance(model.history, list):
            for entry in model.history:
                if isinstance(entry, dict) and "version" in entry and "job_id" in entry:
                    obs_snapshots.append(
                        AgentObservationSnapshot(
                            version=int(entry["version"]),
                            job_id=UUID(str(entry["job_id"])),
                            observation_type=str(entry.get("observation_type", "observation")),
                            summary=str(entry.get("summary", "")),
                            state_reference=copy.deepcopy(entry.get("state_reference", {})),
                            recorded_at=datetime.fromisoformat(str(entry["recorded_at"])),
                        )
                    )

        return AgentSharedStateSnapshot(
            id=model.id,
            owner_id=model.owner_id,
            concept_id=model.concept_id,
            job_id=model.job_id,
            state_key=model.state_key,
            version=model.version,
            observation_type=model.observation_type,
            summary=model.summary,
            state_reference=copy.deepcopy(model.state_reference),
            metadata=copy.deepcopy(model.state_metadata) if model.state_metadata is not None else None,
            history=tuple(obs_snapshots),
            created_at=model.created_at,
            updated_at=model.updated_at,
        )

    def _to_message_snapshot(self, model: AgentMessage) -> AgentMessageSnapshot:
        return AgentMessageSnapshot(
            id=model.id,
            owner_id=model.owner_id,
            sender_job_id=model.sender_job_id,
            sender_role=model.sender_role,
            recipient_role=model.recipient_role,
            recipient_job_id=model.recipient_job_id,
            concept_id=model.concept_id,
            state_id=model.state_id,
            message_type=model.message_type,
            status=model.status,
            summary=model.summary,
            payload=copy.deepcopy(model.payload),
            metadata=copy.deepcopy(model.message_metadata) if model.message_metadata is not None else None,
            created_at=model.created_at,
            updated_at=model.updated_at,
        )
