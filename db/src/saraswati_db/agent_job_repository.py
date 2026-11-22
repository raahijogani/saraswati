"""PostgreSQL-backed owner-scoped persistence repository for learning agent jobs.

Architectural and safety boundaries:
1. Owner-bound caller-transaction repository:
   Callers manage transaction lifecycle (commit, rollback, close). The repository
   flushes to validate state against database constraints, but never commits,
   rolls back, or closes the database session.
2. Complete owner isolation:
   Every query strictly scopes by owner_id. Foreign jobs are indistinguishable
   from nonexistent jobs and always raise AgentJobNotFoundError.
3. Pure immutable projections:
   Returns detached frozen AgentJobSnapshot instances with zero ORM leakage.
   Mutable nested metadata is deepcopied.
4. Input bounds and pre-SQL validation:
   Strict exact type checking and numeric boundary checks before SQL statement
   construction. Python bool is rejected where int is expected.
5. Finite closed roles and lifecycle states:
   Roles: planner, prober, teacher, assessor.
   Statuses: queued, running, completed, failed, cancelled.
   Enforces legal state transitions and idempotent cancellation.
6. Secret, prompt, and learner blob protection:
   Does not store prompts, bearer/session tokens, provider credentials,
   raw error tracebacks, or learner payloads.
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

from sqlalchemy import select
from sqlalchemy.orm import Session

from saraswati_db.models import AgentJob, AgentJobStatus, AgentRole

__all__ = [
    "AgentJobBudgetExhaustedError",
    "AgentJobNotFoundError",
    "AgentJobRepository",
    "AgentJobRepositoryError",
    "AgentJobSnapshot",
    "AgentJobStateError",
    "AgentJobStatus",
    "AgentJobValidationError",
    "AgentRole",
    "LEGAL_TRANSITIONS",
    "TERMINAL_STATUSES",
    "VALID_ROLES",
    "VALID_STATUSES",
]

# Closed finite role and lifecycle sets
VALID_ROLES: Final[frozenset[str]] = frozenset(
    {r.value for r in AgentRole}
)
VALID_STATUSES: Final[frozenset[str]] = frozenset(
    {s.value for s in AgentJobStatus}
)
TERMINAL_STATUSES: Final[frozenset[str]] = frozenset(
    {
        AgentJobStatus.COMPLETED.value,
        AgentJobStatus.FAILED.value,
        AgentJobStatus.CANCELLED.value,
    }
)

LEGAL_TRANSITIONS: Final[dict[str, frozenset[str]]] = {
    AgentJobStatus.QUEUED.value: frozenset(
        {AgentJobStatus.RUNNING.value, AgentJobStatus.CANCELLED.value}
    ),
    AgentJobStatus.RUNNING.value: frozenset(
        {
            AgentJobStatus.COMPLETED.value,
            AgentJobStatus.FAILED.value,
            AgentJobStatus.CANCELLED.value,
        }
    ),
    AgentJobStatus.COMPLETED.value: frozenset(),
    AgentJobStatus.FAILED.value: frozenset(),
    AgentJobStatus.CANCELLED.value: frozenset(),
}

# Limits and validation constants
MIN_TURNS: Final[int] = 1
MAX_TURNS: Final[int] = 10000
MIN_OUTPUT_TOKENS: Final[int] = 1
MAX_OUTPUT_TOKENS: Final[int] = 10000000
MAX_METADATA_SIZE_BYTES: Final[int] = 65536
MAX_METADATA_STRING_LEN: Final[int] = 4096
MAX_ERROR_CODE_LEN: Final[int] = 64
DEFAULT_LIST_LIMIT: Final[int] = 50
MAX_LIST_LIMIT: Final[int] = 500

_ERROR_CODE_REGEX = re.compile(r"^[a-z0-9_.-]{1,64}$")
_BEARER_TOKEN_REGEX = re.compile(r"(?i)\bbearer\s+[a-z0-9_.-]+")
_JWT_PATTERN_REGEX = re.compile(r"eyJ[a-zA-Z0-9_-]{10,}\.eyJ[a-zA-Z0-9_-]{10,}")

FORBIDDEN_METADATA_EXACT_KEYS: Final[frozenset[str]] = frozenset(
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
    }
)

FORBIDDEN_KEY_SUBSTRINGS: Final[tuple[str, ...]] = (
    "prompt",
    "credential",
    "bearer",
)

FORBIDDEN_KEY_SUFFIXES: Final[tuple[str, ...]] = (
    "_token",
    "_secret",
    "_password",
    "_key",
)


# =============================================================================
# Exceptions
# =============================================================================

class AgentJobRepositoryError(ValueError):
    """Base exception for all agent job repository errors."""
    pass


class AgentJobNotFoundError(AgentJobRepositoryError):
    """Raised when an agent job is not found or inaccessible to the caller."""

    def __init__(self, message: str = "Agent job not found") -> None:
        super().__init__(message)


class AgentJobValidationError(AgentJobRepositoryError):
    """Raised when input parameters violate types, bounds, or security rules."""
    pass


class AgentJobStateError(AgentJobRepositoryError):
    """Raised when an operation is invalid for the job's current lifecycle status."""
    pass


class AgentJobBudgetExhaustedError(AgentJobRepositoryError):
    """Raised when reservation would exceed job turn or token budget limits."""

    def __init__(self, message: str = "Agent turn budget exhausted") -> None:
        super().__init__(message)


# =============================================================================
# Projections / Dataclasses
# =============================================================================

@dataclass(frozen=True, slots=True)
class AgentJobSnapshot:
    """Detached, immutable projection of an AgentJob record."""

    id: UUID
    owner_id: UUID
    role: str
    status: str
    max_turns: int
    max_requested_output_tokens: int
    turns_reserved: int
    requested_output_tokens_reserved: int
    cancel_requested: bool
    result_metadata: Optional[dict[str, Any]]
    error_code: Optional[str]
    created_at: datetime
    updated_at: datetime
    started_at: Optional[datetime] = None
    finished_at: Optional[datetime] = None

    @property
    def result(self) -> Optional[dict[str, Any]]:
        """Alias property for result_metadata compatibility."""
        return self.result_metadata

    @property
    def remaining_turns(self) -> int:
        """Computed remaining turns available for reservation."""
        return self.max_turns - self.turns_reserved

    @property
    def remaining_requested_output_tokens(self) -> int:
        """Computed remaining requested output tokens available for reservation."""
        return self.max_requested_output_tokens - self.requested_output_tokens_reserved


# =============================================================================
# Validation Helpers
# =============================================================================

def _validate_uuid(val: Any, field_name: str) -> UUID:
    """Validate and return UUID instance, rejecting non-UUID types."""
    if isinstance(val, UUID):
        return val
    if isinstance(val, str) and not isinstance(val, bool):
        try:
            return UUID(val)
        except (ValueError, TypeError, AttributeError):
            raise AgentJobValidationError(f"{field_name} must be a valid UUID") from None
    raise AgentJobValidationError(f"{field_name} must be a UUID")


def _validate_role(role: Any) -> str:
    """Validate role against finite supported learning agent roles."""
    if isinstance(role, AgentRole):
        return role.value
    if type(role) is not str or role not in VALID_ROLES:
        raise AgentJobValidationError("Invalid role")
    return role


def _validate_status(status: Any) -> str:
    """Validate status against finite lifecycle statuses."""
    if isinstance(status, AgentJobStatus):
        return status.value
    if type(status) is not str or status not in VALID_STATUSES:
        raise AgentJobValidationError("Invalid status")
    return status


def _validate_exact_int(
    val: Any,
    field_name: str,
    *,
    min_val: int,
    max_val: int,
) -> int:
    """Validate exact builtin int within inclusive bounds (rejecting bool)."""
    if type(val) is not int or isinstance(val, bool):
        raise AgentJobValidationError(f"{field_name} must be an integer")
    if not (min_val <= val <= max_val):
        raise AgentJobValidationError(
            f"{field_name} must be between {min_val} and {max_val}"
        )
    return val


def _validate_tz_datetime(val: Any, field_name: str) -> Optional[datetime]:
    """Validate optional timezone-aware datetime instance, converted to UTC."""
    if val is None:
        return None
    if not isinstance(val, datetime):
        raise AgentJobValidationError(f"{field_name} must be a datetime instance")
    try:
        offset = val.tzinfo.utcoffset(val)
        if offset is None:
            raise AgentJobValidationError(f"{field_name} must be timezone-aware")
        return val.astimezone(timezone.utc)
    except AgentJobValidationError:
        raise
    except Exception:
        raise AgentJobValidationError("Invalid timezone-aware datetime") from None


def _validate_error_code(error_code: Any) -> Optional[str]:
    """Validate optional sanitized error code."""
    if error_code is None:
        return None
    if type(error_code) is not str or isinstance(error_code, bool):
        raise AgentJobValidationError("error_code must be a string")
    if not error_code or len(error_code) > MAX_ERROR_CODE_LEN:
        raise AgentJobValidationError(
            f"error_code length must be between 1 and {MAX_ERROR_CODE_LEN}"
        )
    if not _ERROR_CODE_REGEX.fullmatch(error_code):
        raise AgentJobValidationError(
            "error_code must contain only lowercase alphanumeric characters, dots, underscores, or hyphens"
        )
    return error_code


def _validate_metadata_value(val: Any, path: str) -> None:
    """Recursively validate JSON metadata values against size and secret patterns."""
    if val is None or isinstance(val, (bool, int)):
        return
    if isinstance(val, float):
        if math.isnan(val) or math.isinf(val):
            raise AgentJobValidationError("Metadata contains a non-finite number")
        return
    if isinstance(val, str):
        if len(val) > MAX_METADATA_STRING_LEN:
            raise AgentJobValidationError(
                f"Metadata string exceeds maximum length of {MAX_METADATA_STRING_LEN}"
            )
        if _BEARER_TOKEN_REGEX.search(val):
            raise AgentJobValidationError("Bearer token pattern detected")
        if _JWT_PATTERN_REGEX.search(val):
            raise AgentJobValidationError("JWT credential pattern detected")
        if "-----BEGIN " in val:
            raise AgentJobValidationError("Cryptographic key pattern detected")
        if "Traceback (most recent call last):" in val:
            raise AgentJobValidationError("Raw traceback detected")
        return
    if isinstance(val, list):
        for idx, item in enumerate(val):
            _validate_metadata_value(item, f"{path}[{idx}]")
        return
    if isinstance(val, dict):
        for k, v in val.items():
            _validate_metadata_key(k, path)
            _validate_metadata_value(v, f"{path}.{k}")
        return
    raise AgentJobValidationError("Metadata contains an unsupported value")


def _validate_metadata_key(key: Any, path: str) -> None:
    """Validate metadata key name against security rules and bounded length."""
    if type(key) is not str or isinstance(key, bool) or not key:
        raise AgentJobValidationError("Metadata keys must be non-empty strings")
    if len(key) > 64:
        raise AgentJobValidationError("Metadata key is too long")

    k_lower = key.lower()
    if k_lower in FORBIDDEN_METADATA_EXACT_KEYS:
        raise AgentJobValidationError("Forbidden metadata key")
    for sub in FORBIDDEN_KEY_SUBSTRINGS:
        if sub in k_lower:
            raise AgentJobValidationError("Forbidden metadata key")
    for suffix in FORBIDDEN_KEY_SUFFIXES:
        if k_lower.endswith(suffix):
            raise AgentJobValidationError("Forbidden metadata key")


def _validate_result_metadata(metadata: Any) -> Optional[dict[str, Any]]:
    """Validate result metadata dictionary, bounding size and preventing leaks."""
    if metadata is None:
        return None
    if type(metadata) is not dict or isinstance(metadata, bool):
        raise AgentJobValidationError("result_metadata must be a dictionary")

    try:
        serialized = json.dumps(metadata)
    except (TypeError, ValueError):
        raise AgentJobValidationError("result_metadata is not JSON-serializable") from None

    if len(serialized.encode("utf-8")) > MAX_METADATA_SIZE_BYTES:
        raise AgentJobValidationError(
            f"result_metadata size exceeds maximum limit of {MAX_METADATA_SIZE_BYTES} bytes"
        )

    for k, v in metadata.items():
        _validate_metadata_key(k, "root")
        _validate_metadata_value(v, f"root.{k}")

    return copy.deepcopy(metadata)


# =============================================================================
# Repository
# =============================================================================

class AgentJobRepository:
    """Caller-transaction repository for bounded learning agent jobs."""

    def __init__(self, session: Session, owner_id: UUID | str) -> None:
        """Initialize repository bound to a specific owner and caller session.

        Does not commit, rollback, or close the session.
        """
        if session is None:
            raise AgentJobValidationError("Database session is required")
        self.session = session
        self.owner_id = _validate_uuid(owner_id, "owner_id")

    def _to_snapshot(self, model: AgentJob) -> AgentJobSnapshot:
        """Construct an immutable detached projection from an ORM model."""
        meta = (
            copy.deepcopy(model.result_metadata)
            if model.result_metadata is not None
            else None
        )
        return AgentJobSnapshot(
            id=model.id,
            owner_id=model.owner_id,
            role=model.role,
            status=model.status,
            max_turns=model.max_turns,
            max_requested_output_tokens=model.max_requested_output_tokens,
            turns_reserved=model.turns_reserved,
            requested_output_tokens_reserved=model.requested_output_tokens_reserved,
            cancel_requested=model.cancel_requested,
            result_metadata=meta,
            error_code=model.error_code,
            created_at=model.created_at,
            updated_at=model.updated_at,
            started_at=model.started_at,
            finished_at=model.finished_at,
        )

    def _fetch_model(self, job_id: UUID) -> AgentJob:
        """Fetch model entity strictly scoped to repository owner.

        Raises AgentJobNotFoundError if missing or owned by another user.
        """
        stmt = select(AgentJob).where(
            AgentJob.id == job_id,
            AgentJob.owner_id == self.owner_id,
        )
        job = self.session.scalar(stmt)
        if job is None:
            raise AgentJobNotFoundError("Agent job not found")
        return job

    def create(
        self,
        *,
        role: str | AgentRole,
        max_turns: int,
        max_requested_output_tokens: int,
        job_id: Optional[UUID | str] = None,
        turns_reserved: int = 0,
        requested_output_tokens_reserved: int = 0,
        **forbidden_kwargs: Any,
    ) -> AgentJobSnapshot:
        """Create a new agent job in queued status.

        Rejects secret, prompt, or raw error keyword arguments.
        Flushes to validate against database constraints without committing.
        """
        if forbidden_kwargs:
            raise AgentJobValidationError("Unexpected or disallowed arguments")

        role_str = _validate_role(role)
        validated_max_turns = _validate_exact_int(
            max_turns, "max_turns", min_val=MIN_TURNS, max_val=MAX_TURNS
        )
        validated_max_tokens = _validate_exact_int(
            max_requested_output_tokens,
            "max_requested_output_tokens",
            min_val=MIN_OUTPUT_TOKENS,
            max_val=MAX_OUTPUT_TOKENS,
        )
        validated_turns_reserved = _validate_exact_int(
            turns_reserved,
            "turns_reserved",
            min_val=0,
            max_val=validated_max_turns,
        )
        validated_tokens_reserved = _validate_exact_int(
            requested_output_tokens_reserved,
            "requested_output_tokens_reserved",
            min_val=0,
            max_val=validated_max_tokens,
        )
        if validated_tokens_reserved < validated_turns_reserved:
            raise AgentJobValidationError("Reserved output tokens cannot be below reserved turns")

        jid = _validate_uuid(job_id, "job_id") if job_id is not None else None

        job = AgentJob(
            owner_id=self.owner_id,
            role=role_str,
            status=AgentJobStatus.QUEUED.value,
            max_turns=validated_max_turns,
            max_requested_output_tokens=validated_max_tokens,
            turns_reserved=validated_turns_reserved,
            requested_output_tokens_reserved=validated_tokens_reserved,
            cancel_requested=False,
            result_metadata=None,
            error_code=None,
            started_at=None,
            finished_at=None,
        )
        if jid is not None:
            job.id = jid

        self.session.add(job)
        self.session.flush()
        return self._to_snapshot(job)

    # Alias for create
    create_job = create

    def get(self, job_id: UUID | str) -> AgentJobSnapshot:
        """Retrieve an owned agent job by UUID.

        Raises AgentJobNotFoundError if missing or owned by another user.
        """
        jid = _validate_uuid(job_id, "job_id")
        job = self._fetch_model(jid)
        return self._to_snapshot(job)

    # Alias for get
    get_job = get

    def list(
        self,
        *,
        status: Optional[str | AgentJobStatus] = None,
        role: Optional[str | AgentRole] = None,
        limit: int = DEFAULT_LIST_LIMIT,
        after_id: Optional[UUID | str] = None,
    ) -> list[AgentJobSnapshot]:
        """List owned agent jobs with keyset pagination and optional filters."""
        validated_limit = _validate_exact_int(
            limit, "limit", min_val=1, max_val=MAX_LIST_LIMIT
        )

        stmt = select(AgentJob).where(AgentJob.owner_id == self.owner_id)

        if status is not None:
            status_str = _validate_status(status)
            stmt = stmt.where(AgentJob.status == status_str)

        if role is not None:
            role_str = _validate_role(role)
            stmt = stmt.where(AgentJob.role == role_str)

        if after_id is not None:
            aid = _validate_uuid(after_id, "after_id")
            stmt = stmt.where(AgentJob.id > aid)

        stmt = stmt.order_by(AgentJob.id.asc()).limit(validated_limit)
        models = self.session.scalars(stmt).all()
        return [self._to_snapshot(m) for m in models]

    # Alias for list
    list_jobs = list

    def cancel(self, job_id: UUID | str) -> AgentJobSnapshot:
        """Idempotently cancel an agent job.

        Transitions queued or running jobs to cancelled, recording finished_at
        and cancel_requested=True.
        Calling cancel on an already cancelled job returns its snapshot idempotently.
        Calling cancel on a completed or failed job raises AgentJobStateError.
        """
        jid = _validate_uuid(job_id, "job_id")
        job = self._fetch_model(jid)

        if job.status == AgentJobStatus.CANCELLED.value:
            # Idempotent: already cancelled
            return self._to_snapshot(job)

        if job.status in (AgentJobStatus.COMPLETED.value, AgentJobStatus.FAILED.value):
            raise AgentJobStateError(
                f"Cannot cancel job in terminal status '{job.status}'"
            )

        now_ts = datetime.now(timezone.utc)
        job.cancel_requested = True
        job.status = AgentJobStatus.CANCELLED.value
        if job.finished_at is None:
            job.finished_at = now_ts

        self.session.flush()
        return self._to_snapshot(job)

    # Alias for cancel
    cancel_job = cancel

    def update(
        self,
        job_id: UUID | str,
        *,
        status: Optional[str | AgentJobStatus] = None,
        turns_reserved: Optional[int] = None,
        requested_output_tokens_reserved: Optional[int] = None,
        cancel_requested: Optional[bool] = None,
        result_metadata: Optional[dict[str, Any]] = None,
        error_code: Optional[str] = None,
        started_at: Optional[datetime] = None,
        finished_at: Optional[datetime] = None,
        **forbidden_kwargs: Any,
    ) -> AgentJobSnapshot:
        """Update job status, reservations, or terminal metadata.

        Enforces legal lifecycle transitions, bounds, and sanitized metadata.
        """
        if forbidden_kwargs:
            raise AgentJobValidationError("Unexpected or disallowed arguments")

        jid = _validate_uuid(job_id, "job_id")
        job = self._fetch_model(jid)
        current_status = job.status
        now_ts = datetime.now(timezone.utc)

        # Handle status transition if requested
        target_status = current_status
        if status is not None:
            target_status = _validate_status(status)
            if target_status != current_status:
                if current_status in TERMINAL_STATUSES:
                    raise AgentJobStateError(
                        f"Cannot transition from terminal status '{current_status}' to '{target_status}'"
                    )
                allowed_next = LEGAL_TRANSITIONS.get(current_status, frozenset())
                if target_status not in allowed_next:
                    raise AgentJobStateError(
                        f"Illegal state transition from '{current_status}' to '{target_status}'"
                    )
                job.status = target_status

                # Status-specific lifecycle timestamp and flag handling
                if target_status == AgentJobStatus.RUNNING.value:
                    if job.started_at is None:
                        job.started_at = (
                            _validate_tz_datetime(started_at, "started_at") or now_ts
                        )
                elif target_status in (
                    AgentJobStatus.COMPLETED.value,
                    AgentJobStatus.FAILED.value,
                    AgentJobStatus.CANCELLED.value,
                ):
                    if job.finished_at is None:
                        job.finished_at = (
                            _validate_tz_datetime(finished_at, "finished_at") or now_ts
                        )
                    if target_status == AgentJobStatus.CANCELLED.value:
                        job.cancel_requested = True

        # Explicit timestamp overrides if provided
        if started_at is not None:
            parsed_started = _validate_tz_datetime(started_at, "started_at")
            if target_status == AgentJobStatus.QUEUED.value and parsed_started is not None:
                raise AgentJobValidationError("queued job cannot have started_at")
            job.started_at = parsed_started

        if finished_at is not None:
            parsed_finished = _validate_tz_datetime(finished_at, "finished_at")
            if (
                target_status in (AgentJobStatus.QUEUED.value, AgentJobStatus.RUNNING.value)
                and parsed_finished is not None
            ):
                raise AgentJobValidationError(
                    f"{target_status} job cannot have finished_at"
                )
            job.finished_at = parsed_finished

        # Check timestamp ordering
        if job.started_at is not None and job.finished_at is not None:
            if job.finished_at < job.started_at:
                raise AgentJobValidationError("finished_at cannot be earlier than started_at")

        # Reservation updates
        if turns_reserved is not None:
            val_turns = _validate_exact_int(
                turns_reserved,
                "turns_reserved",
                min_val=0,
                max_val=job.max_turns,
            )
            if val_turns < job.turns_reserved:
                raise AgentJobValidationError("turns_reserved cannot decrease")
            job.turns_reserved = val_turns

        if requested_output_tokens_reserved is not None:
            val_tokens = _validate_exact_int(
                requested_output_tokens_reserved,
                "requested_output_tokens_reserved",
                min_val=0,
                max_val=job.max_requested_output_tokens,
            )
            if val_tokens < job.requested_output_tokens_reserved:
                raise AgentJobValidationError(
                    "requested_output_tokens_reserved cannot decrease"
                )
            if val_tokens < job.turns_reserved:
                raise AgentJobValidationError("Reserved output tokens cannot be below reserved turns")
            job.requested_output_tokens_reserved = val_tokens

        if turns_reserved is not None and job.requested_output_tokens_reserved < job.turns_reserved:
            raise AgentJobValidationError("Reserved output tokens cannot be below reserved turns")

        # Cancellation flag update
        if cancel_requested is not None:
            if type(cancel_requested) is not bool:
                raise AgentJobValidationError("cancel_requested must be a boolean")
            if job.cancel_requested and not cancel_requested:
                raise AgentJobValidationError(
                    "cancel_requested cannot be reset to false"
                )
            job.cancel_requested = cancel_requested

        # Result metadata update
        if result_metadata is not None:
            if target_status not in (
                AgentJobStatus.COMPLETED.value,
                AgentJobStatus.FAILED.value,
            ):
                raise AgentJobValidationError(
                    "result_metadata can only be set for completed or failed jobs"
                )
            job.result_metadata = _validate_result_metadata(result_metadata)

        # Error code update
        if error_code is not None:
            if target_status != AgentJobStatus.FAILED.value:
                raise AgentJobValidationError(
                    "error_code can only be set for failed jobs"
                )
            job.error_code = _validate_error_code(error_code)

        # Consistency checks for terminal states
        if target_status == AgentJobStatus.COMPLETED.value:
            if job.error_code is not None:
                raise AgentJobValidationError(
                    "completed jobs cannot have an error_code"
                )
        elif target_status == AgentJobStatus.FAILED.value:
            if job.error_code is None:
                raise AgentJobValidationError(
                    "failed jobs require a non-empty sanitized error_code"
                )

        self.session.flush()
        return self._to_snapshot(job)

    # Alias for update
    update_job = update

    def reserve_turn(
        self,
        job_id: UUID | str,
        *,
        max_tokens: int,
    ) -> AgentJobSnapshot:
        """Reserve one turn and max_tokens requested output tokens on a running job.

        Atomic caller-transaction reservation helper.
        Raises AgentJobStateError if the job is not running or has cancel_requested=True.
        Raises AgentJobBudgetExhaustedError if reservations would exceed limits.
        """
        validated_tokens = _validate_exact_int(
            max_tokens, "max_tokens", min_val=1, max_val=MAX_OUTPUT_TOKENS
        )
        jid = _validate_uuid(job_id, "job_id")
        job = self._fetch_model(jid)

        if job.status != AgentJobStatus.RUNNING.value:
            raise AgentJobStateError(
                f"Cannot reserve turn on job with status '{job.status}'"
            )
        if job.cancel_requested:
            raise AgentJobStateError(
                "Cannot reserve turn on job with cancel_requested=True"
            )

        if (
            job.turns_reserved + 1 > job.max_turns
            or job.requested_output_tokens_reserved + validated_tokens
            > job.max_requested_output_tokens
        ):
            raise AgentJobBudgetExhaustedError("Agent turn budget exhausted")

        job.turns_reserved += 1
        job.requested_output_tokens_reserved += validated_tokens

        self.session.flush()
        return self._to_snapshot(job)
