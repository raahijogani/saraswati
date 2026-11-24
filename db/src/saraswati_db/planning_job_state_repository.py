"""PostgreSQL-backed owner-scoped persistence repository for resumable planning job state.

Architectural and safety boundaries:
1. Owner-bound caller-transaction repository:
   Callers manage transaction lifecycle (commit, rollback, close). The repository
   flushes to validate state against database constraints, but never commits,
   rolls back, or closes the database session.
2. Complete owner isolation:
   Every query strictly scopes by owner_id. Foreign jobs, states, and checkpoints
   are indistinguishable from nonexistent entities and raise PlanningJobStateNotFoundError.
3. Optimistic version and concurrency control:
   State updates enforce optimistic concurrency checks against an expected
   version. Version mismatches raise PlanningJobStateConflictError without corrupting state.
4. Pure immutable projections:
   Returns detached frozen PlanningJobStateSnapshot instances with zero ORM leakage.
   Nested structures (progress, checkpoint_data, planning_metadata) are deepcopied.
5. Finite closed roles and lifecycle states:
   Roles: only 'planner' agent jobs may have planning state attached.
   Statuses: queued, running, paused, completed, failed, cancelled.
   Stages: target_resolution, frontier_expansion, knowledge_boundary, pruning, finalization.
6. Secret, prompt, and learner blob protection:
   Does not store prompts, bearer/session tokens, provider credentials, storage keys,
   raw source text, learner evidence/history blobs, or raw error tracebacks.
7. Hostile error and canary sanitization:
   Exceptions use constant sanitized error messages that never reflect untrusted
   input, caller parameters, or canary tokens. All __str__ and __repr__ implementations
   return fixed strings, with causes suppressed (from None).
8. Contract reuse and serialization validation:
   Reuses and validates planning_job_contract serialization/deserialization when available,
   maintaining canonical schema validation and payload size bounds without duplicating
   the planning pipeline state machine.
"""

from __future__ import annotations

import copy
from dataclasses import dataclass
from datetime import datetime, timezone
from enum import Enum, StrEnum
import json
import math
import re
from typing import Any, Final, Optional, Sequence
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from saraswati_db.models import AgentJob, AgentRole, PlanningJobState

# Optional integration with planning_job_contract if available on PYTHONPATH
try:
    from saraswati_api import planning_job_contract as _pjc
except ImportError:
    _pjc = None

__all__ = [
    "CLOSED_JOB_STATUSES",
    "CLOSED_PLANNING_STAGES",
    "CLOSED_STOP_REASONS",
    "DEFAULT_LIST_LIMIT",
    "ERROR_AGENT_JOB_NOT_FOUND",
    "ERROR_FORBIDDEN_CONTENT",
    "ERROR_INVALID_LIMIT",
    "ERROR_INVALID_PLANNING_DATA",
    "ERROR_INVALID_ROLE",
    "ERROR_PLANNING_STATE_NOT_FOUND",
    "ERROR_SCHEMA_VERSION_MISMATCH",
    "ERROR_SECURITY_VIOLATION",
    "ERROR_STALE_WRITE_CONFLICT",
    "MAX_LIST_LIMIT",
    "MAX_METADATA_ENTRIES",
    "MAX_PAYLOAD_SIZE_BYTES",
    "MAX_SERIALIZED_STATE_CHARS",
    "MAX_STRING_LEN",
    "MAX_TITLE_CHARS",
    "MAX_TOPIC_CHARS",
    "MIN_TOPIC_CHARS",
    "PlanningJobStateConflictError",
    "PlanningJobStateNotFoundError",
    "PlanningJobStateRepository",
    "PlanningJobStateRepositoryError",
    "PlanningJobStateSecurityError",
    "PlanningJobStateSnapshot",
    "PlanningJobStateValidationError",
    "SCHEMA_VERSION",
]

# =============================================================================
# Constants and Boundaries
# =============================================================================

SCHEMA_VERSION: Final[int] = 1

MIN_TOPIC_CHARS: Final[int] = 1
MAX_TOPIC_CHARS: Final[int] = 512
MIN_TITLE_CHARS: Final[int] = 1
MAX_TITLE_CHARS: Final[int] = 256
MAX_STRING_LEN: Final[int] = 4096
MAX_PAYLOAD_SIZE_BYTES: Final[int] = 65536
MAX_SERIALIZED_STATE_CHARS: Final[int] = 65536
MAX_METADATA_ENTRIES: Final[int] = 32
DEFAULT_LIST_LIMIT: Final[int] = 50
MAX_LIST_LIMIT: Final[int] = 500

MIN_VERSION: Final[int] = 1
MAX_VERSION: Final[int] = 1000000

CLOSED_JOB_STATUSES: Final[frozenset[str]] = frozenset(
    {"queued", "running", "paused", "completed", "failed", "cancelled"}
)

CLOSED_PLANNING_STAGES: Final[frozenset[str]] = frozenset(
    {
        "target_resolution",
        "frontier_expansion",
        "knowledge_boundary",
        "pruning",
        "finalization",
    }
)

CLOSED_STOP_REASONS: Final[frozenset[str]] = frozenset(
    {
        "completed",
        "target_resolved",
        "target_unresolved",
        "target_ambiguous",
        "frontier_exhausted",
        "knowledge_edge_reached",
        "max_iterations_reached",
        "max_nodes_reached",
    }
)

# Security and Redaction Regex Patterns
_ERROR_CODE_REGEX: Final[re.Pattern[str]] = re.compile(r"^[a-z0-9_.-]{1,64}$")
_BEARER_TOKEN_REGEX: Final[re.Pattern[str]] = re.compile(r"(?i)\bbearer\s+[a-z0-9_.-]+")
_JWT_PATTERN_REGEX: Final[re.Pattern[str]] = re.compile(
    r"eyJ[a-zA-Z0-9_-]{10,}\.eyJ[a-zA-Z0-9_-]{10,}"
)
_TRACEBACK_REGEX: Final[re.Pattern[str]] = re.compile(
    r"Traceback\s+\(most recent call last\):"
)
_PASSWORD_PATTERN_REGEX: Final[re.Pattern[str]] = re.compile(
    r"(?i)(password|secret|apikey|api_key|access_token|private_key)\s*[:=]\s*[^\s]+"
)

# Forbidden metadata / payload keys preventing leakage of prompts, secrets, and raw blobs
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
        "storage_key",
        "storage_keys",
        "raw_error",
        "traceback",
        "stack_trace",
        "exception",
        "learner_payload",
        "learner_state",
        "learner_blob",
        "learner_evidence",
        "learner_history",
        "evidence_blob",
        "history_blob",
        "payload",
        "raw_provider_output",
        "provider_output",
        "raw_source_text",
        "source_text",
    }
)

FORBIDDEN_KEY_SUBSTRINGS: Final[tuple[str, ...]] = (
    "prompt",
    "credential",
    "bearer",
    "secret",
    "evidence_blob",
    "history_blob",
    "storage_key",
)

FORBIDDEN_KEY_SUFFIXES: Final[tuple[str, ...]] = (
    "_token",
    "_secret",
    "_password",
    "_key",
)

# Constant sanitized error messages (never reflecting untrusted inputs or canary tokens)
ERROR_PLANNING_STATE_NOT_FOUND: Final[str] = "Planning job state not found"
ERROR_AGENT_JOB_NOT_FOUND: Final[str] = "Agent job not found"
ERROR_INVALID_ROLE: Final[str] = (
    "Job must have planner role for planning state persistence"
)
ERROR_STALE_WRITE_CONFLICT: Final[str] = (
    "Stale write conflict on planning job state"
)
ERROR_SECURITY_VIOLATION: Final[str] = (
    "Planning job security policy violation"
)
ERROR_SCHEMA_VERSION_MISMATCH: Final[str] = (
    "Planning job schema version mismatch"
)
ERROR_INVALID_PLANNING_DATA: Final[str] = "Invalid planning job state data"
ERROR_INVALID_LIMIT: Final[str] = (
    "limit must be an integer between 1 and 500"
)
ERROR_FORBIDDEN_CONTENT: Final[str] = (
    "Forbidden content detected in payload or metadata"
)


# =============================================================================
# Exceptions
# =============================================================================

class PlanningJobStateRepositoryError(ValueError):
    """Base exception for all planning job state repository errors."""

    _MESSAGE: Final[str] = ERROR_INVALID_PLANNING_DATA

    def __init__(self, message: str = ERROR_INVALID_PLANNING_DATA, *args: object, **kwargs: object) -> None:
        super().__init__(self._MESSAGE)

    def __str__(self) -> str:
        return self._MESSAGE

    def __repr__(self) -> str:
        return f"{self.__class__.__name__}({self._MESSAGE!r})"


class PlanningJobStateNotFoundError(PlanningJobStateRepositoryError):
    """Raised when a planning job state or referenced agent job is not found."""

    _MESSAGE: Final[str] = ERROR_PLANNING_STATE_NOT_FOUND

    def __init__(self, message: str = ERROR_PLANNING_STATE_NOT_FOUND, *args: object, **kwargs: object) -> None:
        super().__init__(self._MESSAGE)

    def __str__(self) -> str:
        return self._MESSAGE

    def __repr__(self) -> str:
        return f"{self.__class__.__name__}({self._MESSAGE!r})"


class PlanningJobStateValidationError(PlanningJobStateRepositoryError):
    """Raised when parameters violate bounds, types, or planning job state rules."""

    _MESSAGE: Final[str] = ERROR_INVALID_PLANNING_DATA

    def __init__(self, message: str = ERROR_INVALID_PLANNING_DATA, *args: object, **kwargs: object) -> None:
        super().__init__(self._MESSAGE)

    def __str__(self) -> str:
        return self._MESSAGE

    def __repr__(self) -> str:
        return f"{self.__class__.__name__}({self._MESSAGE!r})"


class PlanningJobStateConflictError(PlanningJobStateRepositoryError):
    """Raised when an optimistic expected-version conflict or duplicate record is detected."""

    _MESSAGE: Final[str] = ERROR_STALE_WRITE_CONFLICT

    def __init__(self, message: str = ERROR_STALE_WRITE_CONFLICT, *args: object, **kwargs: object) -> None:
        super().__init__(self._MESSAGE)

    def __str__(self) -> str:
        return self._MESSAGE

    def __repr__(self) -> str:
        return f"{self.__class__.__name__}({self._MESSAGE!r})"


class PlanningJobStateSecurityError(PlanningJobStateRepositoryError):
    """Raised when forbidden content, prompts, secrets, or keys are detected."""

    _MESSAGE: Final[str] = ERROR_SECURITY_VIOLATION

    def __init__(self, message: str = ERROR_SECURITY_VIOLATION, *args: object, **kwargs: object) -> None:
        super().__init__(self._MESSAGE)

    def __str__(self) -> str:
        return self._MESSAGE

    def __repr__(self) -> str:
        return f"{self.__class__.__name__}({self._MESSAGE!r})"


# =============================================================================
# Projections / Snapshots
# =============================================================================

@dataclass(frozen=True, slots=True)
class PlanningJobStateSnapshot:
    """Detached, immutable projection of a PlanningJobState record."""

    id: UUID
    owner_id: UUID
    job_id: UUID
    status: str
    current_stage: str
    topic: str
    target_concept_id: Optional[UUID]
    target_concept_key: Optional[str]
    target_concept_title: Optional[str]
    progress: dict[str, Any]
    checkpoint_data: Optional[dict[str, Any]]
    serialized_state: Optional[str]
    planning_metadata: Optional[dict[str, Any]]
    stop_reason: Optional[str]
    error_code: Optional[str]
    error_message: Optional[str]
    version: int
    schema_version: int
    created_at: datetime
    updated_at: datetime

    @property
    def checkpoint(self) -> Optional[dict[str, Any]]:
        """Alias for checkpoint_data."""
        return self.checkpoint_data

    @property
    def metadata(self) -> Optional[dict[str, Any]]:
        """Alias for planning_metadata."""
        return self.planning_metadata

    def to_planning_state(self) -> Any:
        """Deserialize into PlanningJobState contract instance if available."""
        if _pjc is None:
            raise PlanningJobStateRepositoryError(
                "planning_job_contract module is not available in environment"
            ) from None
        if self.serialized_state:
            return _pjc.deserialize_planning_state(
                self.serialized_state, expected_owner_id=self.owner_id
            )
        # Construct via contract create
        return _pjc.create_planning_job(
            job_id=self.job_id,
            owner_id=self.owner_id,
            topic=self.topic,
        )

    def to_checkpoint(self) -> Any:
        """Deserialize into PlanningJobCheckpoint contract instance if available."""
        if _pjc is None:
            raise PlanningJobStateRepositoryError(
                "planning_job_contract module is not available in environment"
            ) from None
        if not self.checkpoint_data:
            return None
        serialized = json.dumps(self.checkpoint_data, sort_keys=True)
        return _pjc.deserialize_checkpoint(
            serialized, expected_owner_id=self.owner_id
        )


# =============================================================================
# Validation and Security Helpers
# =============================================================================

def _validate_exact_uuid(val: Any) -> UUID:
    """Validate exact UUID type or lowercase canonical UUID string."""
    if val is None or isinstance(val, bool) or isinstance(val, (int, float)):
        raise PlanningJobStateValidationError(ERROR_INVALID_PLANNING_DATA) from None
    if isinstance(val, UUID):
        if type(val) is not UUID:
            raise PlanningJobStateValidationError(ERROR_INVALID_PLANNING_DATA) from None
        return val
    if isinstance(val, str):
        if len(val) != 36:
            raise PlanningJobStateValidationError(ERROR_INVALID_PLANNING_DATA) from None
        try:
            parsed = UUID(val)
        except (ValueError, TypeError, AttributeError):
            raise PlanningJobStateValidationError(ERROR_INVALID_PLANNING_DATA) from None
        if str(parsed).lower() != val.lower():
            raise PlanningJobStateValidationError(ERROR_INVALID_PLANNING_DATA) from None
        return parsed
    raise PlanningJobStateValidationError(ERROR_INVALID_PLANNING_DATA) from None


def _validate_optional_uuid(val: Any) -> Optional[UUID]:
    """Validate optional UUID value."""
    if val is None:
        return None
    return _validate_exact_uuid(val)


def _check_forbidden_key(key: str) -> None:
    """Check a dictionary key against forbidden keys, substrings, and suffixes."""
    normalized = key.strip().lower()
    if normalized in FORBIDDEN_EXACT_KEYS:
        raise PlanningJobStateSecurityError(ERROR_SECURITY_VIOLATION) from None
    for sub in FORBIDDEN_KEY_SUBSTRINGS:
        if sub in normalized:
            raise PlanningJobStateSecurityError(ERROR_SECURITY_VIOLATION) from None
    for sfx in FORBIDDEN_KEY_SUFFIXES:
        if normalized.endswith(sfx):
            raise PlanningJobStateSecurityError(ERROR_SECURITY_VIOLATION) from None


def _check_forbidden_string_content(val: str) -> None:
    """Inspect string for bearer tokens, JWTs, tracebacks, and secret patterns."""
    if _BEARER_TOKEN_REGEX.search(val):
        raise PlanningJobStateSecurityError(ERROR_SECURITY_VIOLATION) from None
    if _JWT_PATTERN_REGEX.search(val):
        raise PlanningJobStateSecurityError(ERROR_SECURITY_VIOLATION) from None
    if _TRACEBACK_REGEX.search(val):
        raise PlanningJobStateSecurityError(ERROR_SECURITY_VIOLATION) from None
    if _PASSWORD_PATTERN_REGEX.search(val):
        raise PlanningJobStateSecurityError(ERROR_SECURITY_VIOLATION) from None


def _sanitize_and_validate_structure(obj: Any, depth: int = 0) -> Any:
    """Recursively validate object structure for secrets, prompts, and size limits."""
    if depth > 20:
        raise PlanningJobStateValidationError(ERROR_INVALID_PLANNING_DATA) from None

    if obj is None or isinstance(obj, (bool, int, float)):
        if isinstance(obj, float) and (math.isnan(obj) or math.isinf(obj)):
            raise PlanningJobStateValidationError(ERROR_INVALID_PLANNING_DATA) from None
        return obj

    if isinstance(obj, str):
        if len(obj) > MAX_STRING_LEN:
            raise PlanningJobStateValidationError(ERROR_INVALID_PLANNING_DATA) from None
        _check_forbidden_string_content(obj)
        return obj

    if isinstance(obj, (UUID, Enum)):
        return str(obj)

    if isinstance(obj, dict):
        if len(obj) > 200:
            raise PlanningJobStateValidationError(ERROR_INVALID_PLANNING_DATA) from None
        cleaned: dict[str, Any] = {}
        for k, v in obj.items():
            if type(k) is not str:
                raise PlanningJobStateValidationError(ERROR_INVALID_PLANNING_DATA) from None
            if len(k) < 1 or len(k) > 128:
                raise PlanningJobStateValidationError(ERROR_INVALID_PLANNING_DATA) from None
            _check_forbidden_key(k)
            _check_forbidden_string_content(k)
            cleaned[k] = _sanitize_and_validate_structure(v, depth + 1)
        return cleaned

    if isinstance(obj, (list, tuple, set, frozenset)):
        if len(obj) > 500:
            raise PlanningJobStateValidationError(ERROR_INVALID_PLANNING_DATA) from None
        return [_sanitize_and_validate_structure(item, depth + 1) for item in obj]

    raise PlanningJobStateValidationError(ERROR_INVALID_PLANNING_DATA) from None


def _validate_json_dict(
    val: Any,
    field_name: str,
    max_bytes: int = MAX_PAYLOAD_SIZE_BYTES,
    max_entries: Optional[int] = None,
) -> dict[str, Any]:
    """Validate that val is a dictionary free of forbidden content and bounded in size."""
    if val is None:
        return {}
    if type(val) is not dict:
        raise PlanningJobStateValidationError(ERROR_INVALID_PLANNING_DATA) from None
    if max_entries is not None and len(val) > max_entries:
        raise PlanningJobStateValidationError(ERROR_INVALID_PLANNING_DATA) from None

    cleaned = _sanitize_and_validate_structure(val)
    try:
        encoded = json.dumps(cleaned, separators=(",", ":"), sort_keys=True)
    except (TypeError, ValueError, OverflowError):
        raise PlanningJobStateValidationError(ERROR_INVALID_PLANNING_DATA) from None

    if len(encoded.encode("utf-8")) > max_bytes:
        raise PlanningJobStateValidationError(ERROR_INVALID_PLANNING_DATA) from None

    return cleaned


def _validate_bounded_str(
    val: Any,
    min_len: int,
    max_len: int,
    allow_newlines: bool = True,
) -> str:
    """Validate string length bounds and security content."""
    if type(val) is not str:
        raise PlanningJobStateValidationError(ERROR_INVALID_PLANNING_DATA) from None
    stripped = val.strip() if not allow_newlines else val
    if len(stripped) < min_len or len(val) > max_len:
        raise PlanningJobStateValidationError(ERROR_INVALID_PLANNING_DATA) from None
    if not allow_newlines and ("\n" in val or "\r" in val):
        raise PlanningJobStateValidationError(ERROR_INVALID_PLANNING_DATA) from None
    _check_forbidden_string_content(val)
    return val


def _validate_status(val: Any) -> str:
    """Validate planning job lifecycle status."""
    status_str = str(val.value if isinstance(val, Enum) else val)
    if status_str not in CLOSED_JOB_STATUSES:
        raise PlanningJobStateValidationError(ERROR_INVALID_PLANNING_DATA) from None
    return status_str


def _validate_stage(val: Any) -> str:
    """Validate planning stage."""
    stage_str = str(val.value if isinstance(val, Enum) else val)
    if stage_str not in CLOSED_PLANNING_STAGES:
        raise PlanningJobStateValidationError(ERROR_INVALID_PLANNING_DATA) from None
    return stage_str


def _validate_stop_reason(val: Any) -> Optional[str]:
    """Validate optional planning stop reason."""
    if val is None:
        return None
    val_str = str(val.value if isinstance(val, Enum) else val)
    if val_str not in CLOSED_STOP_REASONS and not _ERROR_CODE_REGEX.match(val_str):
        raise PlanningJobStateValidationError(ERROR_INVALID_PLANNING_DATA) from None
    if len(val_str) > 64:
        raise PlanningJobStateValidationError(ERROR_INVALID_PLANNING_DATA) from None
    return val_str


def _validate_error_code(val: Any) -> Optional[str]:
    """Validate optional error code."""
    if val is None:
        return None
    code_str = str(val.value if isinstance(val, Enum) else val)
    if not _ERROR_CODE_REGEX.match(code_str) or len(code_str) > 64:
        raise PlanningJobStateValidationError(ERROR_INVALID_PLANNING_DATA) from None
    return code_str


def _validate_error_message(val: Any) -> Optional[str]:
    """Validate optional sanitized error message."""
    if val is None:
        return None
    if type(val) is not str or len(val) > 256:
        raise PlanningJobStateValidationError(ERROR_INVALID_PLANNING_DATA) from None
    _check_forbidden_string_content(val)
    return val


def _extract_or_validate_serialized_state(
    val: Any,
    expected_owner_id: UUID,
    expected_job_id: UUID,
) -> Optional[str]:
    """Validate or extract serialized planning state string."""
    if val is None:
        return None

    # Handle PlanningJobState object from contract
    if hasattr(val, "to_json") and callable(val.to_json):
        if hasattr(val, "owner_id") and _validate_exact_uuid(val.owner_id) != expected_owner_id:
            raise PlanningJobStateValidationError(ERROR_INVALID_PLANNING_DATA) from None
        if hasattr(val, "job_id") and _validate_exact_uuid(val.job_id) != expected_job_id:
            raise PlanningJobStateValidationError(ERROR_INVALID_PLANNING_DATA) from None
        val_str = val.to_json()
    elif type(val) is str:
        val_str = val
    else:
        raise PlanningJobStateValidationError(ERROR_INVALID_PLANNING_DATA) from None

    if len(val_str) > MAX_SERIALIZED_STATE_CHARS:
        raise PlanningJobStateValidationError(ERROR_INVALID_PLANNING_DATA) from None

    _check_forbidden_string_content(val_str)

    # Use contract deserialization if available
    if _pjc is not None:
        try:
            state = _pjc.deserialize_planning_state(
                val_str, expected_owner_id=expected_owner_id
            )
            if state.job_id != expected_job_id:
                raise PlanningJobStateValidationError(ERROR_INVALID_PLANNING_DATA) from None
            canonical = state.to_json()
            if len(canonical) > MAX_SERIALIZED_STATE_CHARS:
                raise PlanningJobStateValidationError(ERROR_INVALID_PLANNING_DATA) from None
            return canonical
        except Exception:
            raise PlanningJobStateValidationError(ERROR_INVALID_PLANNING_DATA) from None

    # Fallback JSON validation
    try:
        parsed = json.loads(val_str)
    except Exception:
        raise PlanningJobStateValidationError(ERROR_INVALID_PLANNING_DATA) from None

    if not isinstance(parsed, dict):
        raise PlanningJobStateValidationError(ERROR_INVALID_PLANNING_DATA) from None

    # Validate schema version
    if parsed.get("schema_version") != SCHEMA_VERSION:
        raise PlanningJobStateValidationError(ERROR_SCHEMA_VERSION_MISMATCH) from None

    # Validate owner_id and job_id
    raw_oid = parsed.get("owner_id")
    raw_jid = parsed.get("job_id")
    if _validate_exact_uuid(raw_oid) != expected_owner_id or _validate_exact_uuid(raw_jid) != expected_job_id:
        raise PlanningJobStateValidationError(ERROR_INVALID_PLANNING_DATA) from None

    # Security check on parsed structure
    _sanitize_and_validate_structure(parsed)

    return json.dumps(parsed, sort_keys=True, separators=(",", ":"))


def _extract_or_validate_checkpoint(val: Any, expected_owner_id: UUID) -> Optional[dict[str, Any]]:
    """Validate or extract checkpoint data dictionary."""
    if val is None:
        return None

    if hasattr(val, "to_dict") and callable(val.to_dict):
        d = val.to_dict()
    elif hasattr(val, "to_json") and callable(val.to_json):
        try:
            d = json.loads(val.to_json())
        except Exception:
            raise PlanningJobStateValidationError(ERROR_INVALID_PLANNING_DATA) from None
    elif type(val) is dict:
        d = val
    elif type(val) is str:
        try:
            d = json.loads(val)
        except Exception:
            raise PlanningJobStateValidationError(ERROR_INVALID_PLANNING_DATA) from None
    else:
        raise PlanningJobStateValidationError(ERROR_INVALID_PLANNING_DATA) from None

    if not isinstance(d, dict):
        raise PlanningJobStateValidationError(ERROR_INVALID_PLANNING_DATA) from None

    if _pjc is not None:
        try:
            cp_json = json.dumps(d, sort_keys=True)
            cp = _pjc.deserialize_checkpoint(cp_json, expected_owner_id=expected_owner_id)
            d = json.loads(cp.to_json())
            # The planning contract's event `payload` key is a safe, typed field;
            # do not run it through the generic metadata forbidden-key filter.
            canonical_bytes = len(json.dumps(d, sort_keys=True, separators=(",", ":")).encode("utf-8"))
            if canonical_bytes > MAX_PAYLOAD_SIZE_BYTES:
                raise PlanningJobStateValidationError(ERROR_INVALID_PLANNING_DATA) from None
            return d
        except PlanningJobStateRepositoryError:
            raise
        except Exception:
            raise PlanningJobStateValidationError(ERROR_INVALID_PLANNING_DATA) from None
    else:
        if "owner_id" in d and _validate_exact_uuid(d["owner_id"]) != expected_owner_id:
            raise PlanningJobStateValidationError(ERROR_INVALID_PLANNING_DATA) from None
        if "schema_version" in d and d["schema_version"] != SCHEMA_VERSION:
            raise PlanningJobStateValidationError(ERROR_SCHEMA_VERSION_MISMATCH) from None

    return _validate_json_dict(d, "checkpoint_data", max_bytes=MAX_PAYLOAD_SIZE_BYTES)


# =============================================================================
# Repository
# =============================================================================

class PlanningJobStateRepository:
    """PostgreSQL-backed owner-scoped persistence repository for planning state."""

    def __init__(self, session: Session, owner_id: UUID | str) -> None:
        self._session: Session = session
        self._owner_id: UUID = _validate_exact_uuid(owner_id)

    @property
    def session(self) -> Session:
        return self._session

    @property
    def owner_id(self) -> UUID:
        return self._owner_id

    def _to_snapshot(self, model: PlanningJobState) -> PlanningJobStateSnapshot:
        """Project ORM model into detached, frozen PlanningJobStateSnapshot."""
        return PlanningJobStateSnapshot(
            id=model.id,
            owner_id=model.owner_id,
            job_id=model.job_id,
            status=model.status,
            current_stage=model.current_stage,
            topic=model.topic,
            target_concept_id=model.target_concept_id,
            target_concept_key=model.target_concept_key,
            target_concept_title=model.target_concept_title,
            progress=copy.deepcopy(model.progress) if model.progress is not None else {},
            checkpoint_data=copy.deepcopy(model.checkpoint_data) if model.checkpoint_data is not None else None,
            serialized_state=model.serialized_state,
            planning_metadata=copy.deepcopy(model.planning_metadata) if model.planning_metadata is not None else None,
            stop_reason=model.stop_reason,
            error_code=model.error_code,
            error_message=model.error_message,
            version=model.version,
            schema_version=model.schema_version,
            created_at=model.created_at,
            updated_at=model.updated_at,
        )

    def _get_verified_planner_job(self, job_id: UUID) -> AgentJob:
        """Fetch AgentJob belonging to owner and verify planner role."""
        stmt = select(AgentJob).where(
            AgentJob.owner_id == self._owner_id,
            AgentJob.id == job_id,
        )
        job = self._session.scalars(stmt).first()
        if job is None:
            raise PlanningJobStateNotFoundError(ERROR_AGENT_JOB_NOT_FOUND) from None

        role_val = str(job.role.value if isinstance(job.role, Enum) else job.role)
        if role_val != AgentRole.PLANNER.value and role_val != "planner":
            raise PlanningJobStateValidationError(ERROR_INVALID_ROLE) from None

        return job

    def create(
        self,
        job_id: UUID | str,
        topic: str,
        *,
        status: str = "queued",
        current_stage: str = "target_resolution",
        target_concept_id: Optional[UUID | str] = None,
        target_concept_key: Optional[str] = None,
        target_concept_title: Optional[str] = None,
        progress: Optional[dict[str, Any]] = None,
        checkpoint_data: Optional[dict[str, Any] | Any] = None,
        serialized_state: Optional[str | Any] = None,
        planning_metadata: Optional[dict[str, Any]] = None,
        stop_reason: Optional[str] = None,
        error_code: Optional[str] = None,
        error_message: Optional[str] = None,
        state_id: Optional[UUID | str] = None,
        schema_version: int = SCHEMA_VERSION,
    ) -> PlanningJobStateSnapshot:
        """Create a new one-to-one owner/job-scoped planning job state record."""
        valid_job_id = _validate_exact_uuid(job_id)
        valid_state_id = _validate_exact_uuid(state_id) if state_id is not None else None

        if type(schema_version) is not int or schema_version != SCHEMA_VERSION:
            raise PlanningJobStateValidationError(ERROR_SCHEMA_VERSION_MISMATCH) from None

        valid_topic = _validate_bounded_str(
            topic, min_len=MIN_TOPIC_CHARS, max_len=MAX_TOPIC_CHARS, allow_newlines=False
        )
        valid_status = _validate_status(status)
        valid_stage = _validate_stage(current_stage)
        valid_target_id = _validate_optional_uuid(target_concept_id)

        valid_target_key: Optional[str] = None
        if target_concept_key is not None:
            valid_target_key = _validate_bounded_str(
                target_concept_key, min_len=1, max_len=128, allow_newlines=False
            )

        valid_target_title: Optional[str] = None
        if target_concept_title is not None:
            valid_target_title = _validate_bounded_str(
                target_concept_title, min_len=MIN_TITLE_CHARS, max_len=MAX_TITLE_CHARS, allow_newlines=False
            )

        valid_progress = _validate_json_dict(progress, "progress") if progress is not None else {}
        valid_checkpoint = _extract_or_validate_checkpoint(checkpoint_data, self._owner_id)
        valid_serialized = _extract_or_validate_serialized_state(
            serialized_state, self._owner_id, valid_job_id
        )
        valid_metadata = (
            _validate_json_dict(
                planning_metadata, "planning_metadata", max_entries=MAX_METADATA_ENTRIES
            )
            if planning_metadata is not None
            else None
        )
        valid_stop = _validate_stop_reason(stop_reason)
        valid_err_code = _validate_error_code(error_code)
        valid_err_msg = _validate_error_message(error_message)

        # Enforce planner role on existing owned AgentJob
        self._get_verified_planner_job(valid_job_id)

        # Check for existing state for this job
        existing_stmt = select(PlanningJobState).where(
            PlanningJobState.owner_id == self._owner_id,
            PlanningJobState.job_id == valid_job_id,
        )
        if self._session.scalars(existing_stmt).first() is not None:
            raise PlanningJobStateConflictError(
                "Planning job state already exists for this job"
            ) from None

        model = PlanningJobState(
            id=valid_state_id,
            owner_id=self._owner_id,
            job_id=valid_job_id,
            version=1,
            schema_version=SCHEMA_VERSION,
            status=valid_status,
            current_stage=valid_stage,
            topic=valid_topic,
            target_concept_id=valid_target_id,
            target_concept_key=valid_target_key,
            target_concept_title=valid_target_title,
            progress=valid_progress,
            checkpoint_data=valid_checkpoint,
            serialized_state=valid_serialized,
            planning_metadata=valid_metadata,
            stop_reason=valid_stop,
            error_code=valid_err_code,
            error_message=valid_err_msg,
        )

        self._session.add(model)
        try:
            self._session.flush()
        except IntegrityError:
            raise PlanningJobStateConflictError(
                "Integrity conflict creating planning job state"
            ) from None

        return self._to_snapshot(model)

    def get(self, job_id: UUID | str) -> PlanningJobStateSnapshot:
        """Retrieve planning job state by job_id for this owner."""
        valid_job_id = _validate_exact_uuid(job_id)
        stmt = select(PlanningJobState).where(
            PlanningJobState.owner_id == self._owner_id,
            PlanningJobState.job_id == valid_job_id,
        )
        model = self._session.scalars(stmt).first()
        if model is None:
            raise PlanningJobStateNotFoundError(ERROR_PLANNING_STATE_NOT_FOUND) from None
        return self._to_snapshot(model)

    def get_by_id(self, state_id: UUID | str) -> PlanningJobStateSnapshot:
        """Retrieve planning job state by primary key id for this owner."""
        valid_id = _validate_exact_uuid(state_id)
        stmt = select(PlanningJobState).where(
            PlanningJobState.owner_id == self._owner_id,
            PlanningJobState.id == valid_id,
        )
        model = self._session.scalars(stmt).first()
        if model is None:
            raise PlanningJobStateNotFoundError(ERROR_PLANNING_STATE_NOT_FOUND) from None
        return self._to_snapshot(model)

    def update(
        self,
        job_id: UUID | str,
        *,
        status: Optional[str] = None,
        current_stage: Optional[str] = None,
        topic: Optional[str] = None,
        target_concept_id: Optional[UUID | str] = None,
        target_concept_key: Optional[str] = None,
        target_concept_title: Optional[str] = None,
        progress: Optional[dict[str, Any]] = None,
        checkpoint_data: Optional[dict[str, Any] | Any] = None,
        serialized_state: Optional[str | Any] = None,
        planning_metadata: Optional[dict[str, Any]] = None,
        stop_reason: Optional[str] = None,
        clear_stop_reason: bool = False,
        error_code: Optional[str] = None,
        error_message: Optional[str] = None,
        expected_version: Optional[int] = None,
    ) -> PlanningJobStateSnapshot:
        """Update planning job state with optimistic version concurrency checks."""
        valid_job_id = _validate_exact_uuid(job_id)
        stmt = select(PlanningJobState).where(
            PlanningJobState.owner_id == self._owner_id,
            PlanningJobState.job_id == valid_job_id,
        )
        model = self._session.scalars(stmt).first()
        if model is None:
            raise PlanningJobStateNotFoundError(ERROR_PLANNING_STATE_NOT_FOUND) from None

        if expected_version is not None:
            if type(expected_version) is not int or expected_version < 1:
                raise PlanningJobStateValidationError(ERROR_INVALID_PLANNING_DATA) from None
            if model.version != expected_version:
                raise PlanningJobStateConflictError(ERROR_STALE_WRITE_CONFLICT) from None

        if status is not None:
            model.status = _validate_status(status)

        if current_stage is not None:
            model.current_stage = _validate_stage(current_stage)

        if topic is not None:
            model.topic = _validate_bounded_str(
                topic, min_len=MIN_TOPIC_CHARS, max_len=MAX_TOPIC_CHARS, allow_newlines=False
            )

        if target_concept_id is not None:
            model.target_concept_id = _validate_optional_uuid(target_concept_id)

        if target_concept_key is not None:
            model.target_concept_key = _validate_bounded_str(
                target_concept_key, min_len=1, max_len=128, allow_newlines=False
            )

        if target_concept_title is not None:
            model.target_concept_title = _validate_bounded_str(
                target_concept_title, min_len=MIN_TITLE_CHARS, max_len=MAX_TITLE_CHARS, allow_newlines=False
            )

        if progress is not None:
            model.progress = _validate_json_dict(progress, "progress")

        if checkpoint_data is not None:
            model.checkpoint_data = _extract_or_validate_checkpoint(checkpoint_data, self._owner_id)

        if serialized_state is not None:
            model.serialized_state = _extract_or_validate_serialized_state(
                serialized_state, self._owner_id, valid_job_id
            )

        if planning_metadata is not None:
            model.planning_metadata = _validate_json_dict(
                planning_metadata, "planning_metadata", max_entries=MAX_METADATA_ENTRIES
            )

        if clear_stop_reason:
            model.stop_reason = None
        elif stop_reason is not None:
            model.stop_reason = _validate_stop_reason(stop_reason)

        if error_code is not None:
            model.error_code = _validate_error_code(error_code)

        if error_message is not None:
            model.error_message = _validate_error_message(error_message)

        model.version += 1

        try:
            self._session.flush()
        except IntegrityError:
            raise PlanningJobStateConflictError(
                "Integrity conflict updating planning job state"
            ) from None

        return self._to_snapshot(model)

    def update_checkpoint(
        self,
        job_id: UUID | str,
        checkpoint: dict[str, Any] | Any,
        *,
        status: Optional[str] = None,
        current_stage: Optional[str] = None,
        progress: Optional[dict[str, Any]] = None,
        planning_metadata: Optional[dict[str, Any]] = None,
        stop_reason: Optional[str] = None,
        serialized_state: Optional[str | Any] = None,
        expected_version: Optional[int] = None,
    ) -> PlanningJobStateSnapshot:
        """Update checkpoint and planning state with optimistic concurrency control."""
        return self.update(
            job_id=job_id,
            checkpoint_data=checkpoint,
            status=status,
            current_stage=current_stage,
            progress=progress,
            planning_metadata=planning_metadata,
            stop_reason=stop_reason,
            serialized_state=serialized_state,
            expected_version=expected_version,
        )

    def upsert(
        self,
        job_id: UUID | str,
        topic: str,
        *,
        status: str = "queued",
        current_stage: str = "target_resolution",
        target_concept_id: Optional[UUID | str] = None,
        target_concept_key: Optional[str] = None,
        target_concept_title: Optional[str] = None,
        progress: Optional[dict[str, Any]] = None,
        checkpoint_data: Optional[dict[str, Any] | Any] = None,
        serialized_state: Optional[str | Any] = None,
        planning_metadata: Optional[dict[str, Any]] = None,
        stop_reason: Optional[str] = None,
        error_code: Optional[str] = None,
        error_message: Optional[str] = None,
        expected_version: Optional[int] = None,
    ) -> PlanningJobStateSnapshot:
        """Create or update planning job state with optimistic version control."""
        valid_job_id = _validate_exact_uuid(job_id)
        stmt = select(PlanningJobState).where(
            PlanningJobState.owner_id == self._owner_id,
            PlanningJobState.job_id == valid_job_id,
        )
        existing = self._session.scalars(stmt).first()
        if existing is None:
            if expected_version is not None and expected_version != 1:
                raise PlanningJobStateConflictError(ERROR_STALE_WRITE_CONFLICT) from None
            return self.create(
                job_id=valid_job_id,
                topic=topic,
                status=status,
                current_stage=current_stage,
                target_concept_id=target_concept_id,
                target_concept_key=target_concept_key,
                target_concept_title=target_concept_title,
                progress=progress,
                checkpoint_data=checkpoint_data,
                serialized_state=serialized_state,
                planning_metadata=planning_metadata,
                stop_reason=stop_reason,
                error_code=error_code,
                error_message=error_message,
            )

        return self.update(
            job_id=valid_job_id,
            topic=topic,
            status=status,
            current_stage=current_stage,
            target_concept_id=target_concept_id,
            target_concept_key=target_concept_key,
            target_concept_title=target_concept_title,
            progress=progress,
            checkpoint_data=checkpoint_data,
            serialized_state=serialized_state,
            planning_metadata=planning_metadata,
            stop_reason=stop_reason,
            error_code=error_code,
            error_message=error_message,
            expected_version=expected_version,
        )

    def list(
        self,
        *,
        status: Optional[str] = None,
        current_stage: Optional[str] = None,
        limit: int = DEFAULT_LIST_LIMIT,
        after_id: Optional[UUID | str] = None,
        after_job_id: Optional[UUID | str] = None,
    ) -> list[PlanningJobStateSnapshot]:
        """List planning job states for owner with keyset pagination."""
        if type(limit) is not int or isinstance(limit, bool) or limit < 1 or limit > MAX_LIST_LIMIT:
            raise PlanningJobStateValidationError(ERROR_INVALID_LIMIT) from None

        stmt = select(PlanningJobState).where(PlanningJobState.owner_id == self._owner_id)

        if status is not None:
            valid_status = _validate_status(status)
            stmt = stmt.where(PlanningJobState.status == valid_status)

        if current_stage is not None:
            valid_stage = _validate_stage(current_stage)
            stmt = stmt.where(PlanningJobState.current_stage == valid_stage)

        if after_id is not None:
            aid = _validate_exact_uuid(after_id)
            stmt = stmt.where(PlanningJobState.id > aid)

        if after_job_id is not None:
            ajid = _validate_exact_uuid(after_job_id)
            stmt = stmt.where(PlanningJobState.job_id > ajid)

        stmt = stmt.order_by(PlanningJobState.id.asc()).limit(limit)
        models = self._session.scalars(stmt).all()
        return [self._to_snapshot(m) for m in models]

    # Keyset list alias
    list_jobs = list

    def delete(self, job_id: UUID | str) -> bool:
        """Delete planning job state for owner and job_id."""
        valid_job_id = _validate_exact_uuid(job_id)
        stmt = select(PlanningJobState).where(
            PlanningJobState.owner_id == self._owner_id,
            PlanningJobState.job_id == valid_job_id,
        )
        model = self._session.scalars(stmt).first()
        if model is None:
            raise PlanningJobStateNotFoundError(ERROR_PLANNING_STATE_NOT_FOUND) from None

        self._session.delete(model)
        self._session.flush()
        return True
