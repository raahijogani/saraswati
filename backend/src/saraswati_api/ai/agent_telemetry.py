"""Immutable bounded AgentJob event and per-agent telemetry contracts.

This module defines transport-neutral data boundaries for runtime AgentJob lifecycle
events and per-agent execution telemetry.

Architectural and safety boundaries:
1. Transport-neutral data boundary:
   Pure immutable data transfer objects (DTOs). No live streaming sockets, event buses,
   background workers, database access, or file I/O.
2. Frozen and slotted DTOs:
   Immutable records with strict slotted attributes preventing attribute pollution,
   mutation, and memory overhead.
3. Unknown vs. zero usage preservation:
   Missing token counts, context sizes, and usage metrics remain None and are never
   coerced to fabricated zeroes. Zero is preserved only when explicitly supplied.
4. Exact integer and strict boundary validation:
   Rejects bool, float, strings, and integer subclasses. Enforces non-negative finite
   bounds on all numeric fields and validates cross-field totals when and only when all
   constituent values are known.
5. Timezone and error redaction:
   Normalizes aware timestamps to UTC using a single offset evaluation, mitigating
   hostile timezone callbacks and datetime subclasses. Sanitized constant exceptions
   prevent caller-controlled error canaries or stack diagnostics from leaking.
6. Sequence and replay verification:
   Provides deterministic event construction and sequence validation/replay helper
   suitable for reconnecting consumers, rejecting duplicates and out-of-order events.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import StrEnum
import re
from typing import Any, Final, Literal, Sequence
from uuid import UUID

__all__ = [
    "AGENT_TELEMETRY_VALIDATION_ERROR_MESSAGE",
    "AgentJobEvent",
    "AgentJobEventKind",
    "AgentJobEventReplayer",
    "AgentJobStatus",
    "AgentTelemetry",
    "AgentTelemetryValidationError",
    "KIND_TO_STATUS",
    "MAX_AGENT_COUNT",
    "MAX_ERROR_CODE_LENGTH",
    "MAX_SEQUENCE",
    "MAX_TOKEN_COUNT",
    "TERMINAL_KINDS",
    "VALID_EVENT_KINDS",
    "VALID_JOB_STATUSES",
    "VALID_ROLES",
    "create_agent_job_event",
    "normalize_agent_job_event",
    "normalize_telemetry",
    "replay_events",
]

AGENT_TELEMETRY_VALIDATION_ERROR_MESSAGE: Final[str] = (
    "Invalid agent telemetry event"
)

MAX_TOKEN_COUNT: Final[int] = 100_000_000
MAX_AGENT_COUNT: Final[int] = 10_000
MAX_SEQUENCE: Final[int] = 2**63 - 1
MAX_ERROR_CODE_LENGTH: Final[int] = 64

_ERROR_CODE_RE: Final[re.Pattern[str]] = re.compile(r"\A[a-z0-9_.-]{1,64}\Z")
_UUID_RE: Final[re.Pattern[str]] = re.compile(
    r"\A[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\Z",
    re.IGNORECASE,
)


class AgentJobEventKind(StrEnum):
    """Closed set of runtime agent job lifecycle event kinds."""

    QUEUED = "queued"
    RUNNING = "running"
    PROGRESS = "progress"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


class AgentJobStatus(StrEnum):
    """Closed set of agent job lifecycle statuses."""

    QUEUED = "queued"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


VALID_EVENT_KINDS: Final[frozenset[str]] = frozenset(k.value for k in AgentJobEventKind)
VALID_JOB_STATUSES: Final[frozenset[str]] = frozenset(s.value for s in AgentJobStatus)

VALID_ROLES: Final[frozenset[str]] = frozenset(
    {"planner", "prober", "teacher", "assessor"}
)

KIND_TO_STATUS: Final[dict[AgentJobEventKind, AgentJobStatus]] = {
    AgentJobEventKind.QUEUED: AgentJobStatus.QUEUED,
    AgentJobEventKind.RUNNING: AgentJobStatus.RUNNING,
    AgentJobEventKind.PROGRESS: AgentJobStatus.RUNNING,
    AgentJobEventKind.COMPLETED: AgentJobStatus.COMPLETED,
    AgentJobEventKind.FAILED: AgentJobStatus.FAILED,
    AgentJobEventKind.CANCELLED: AgentJobStatus.CANCELLED,
}

TERMINAL_KINDS: Final[frozenset[AgentJobEventKind]] = frozenset(
    {
        AgentJobEventKind.COMPLETED,
        AgentJobEventKind.FAILED,
        AgentJobEventKind.CANCELLED,
    }
)


class AgentTelemetryValidationError(ValueError):
    """Raised when telemetry or event validation fails.

    Enforces a constant sanitized error message that ignores all constructor
    arguments, preventing caller-controlled text or diagnostic canaries from leaking.
    """

    _MESSAGE: Final[str] = AGENT_TELEMETRY_VALIDATION_ERROR_MESSAGE

    def __init__(self, *args: object, **kwargs: object) -> None:
        super().__init__(self._MESSAGE)

    def __str__(self) -> str:
        return self._MESSAGE

    def __repr__(self) -> str:
        return f"{self.__class__.__name__}({self._MESSAGE!r})"


def _validate_exact_int(
    val: object,
    *,
    min_val: int = 0,
    max_val: int = MAX_TOKEN_COUNT,
) -> int:
    """Validate exact builtin int within bounded range, rejecting bool and subclasses."""
    if type(val) is not int or isinstance(val, bool):
        raise AgentTelemetryValidationError()
    if val < min_val or val > max_val:
        raise AgentTelemetryValidationError()
    return val


def _validate_error_code(code: object) -> str:
    """Validate error code against strict identifier regex and length."""
    if type(code) is not str:
        raise AgentTelemetryValidationError()
    if not _ERROR_CODE_RE.fullmatch(code):
        raise AgentTelemetryValidationError()
    return code


def _validate_job_id(job_id: object) -> UUID:
    """Validate exact UUID instance or strict 36-char hyphenated UUID string."""
    if type(job_id) is UUID:
        val = job_id.int
        if type(val) is not int or not (0 <= val < 1 << 128):
            raise AgentTelemetryValidationError()
        return job_id
    if type(job_id) is str:
        if not _UUID_RE.fullmatch(job_id):
            raise AgentTelemetryValidationError()
        try:
            parsed = UUID(job_id)
            if type(parsed.int) is not int or not (0 <= parsed.int < 1 << 128):
                raise AgentTelemetryValidationError()
            return parsed
        except Exception:
            raise AgentTelemetryValidationError() from None
    raise AgentTelemetryValidationError()


def _validate_role(role: object) -> str:
    """Validate role against closed set of valid learning roles."""
    if type(role) is str:
        if role not in VALID_ROLES:
            raise AgentTelemetryValidationError()
        return role
    if hasattr(role, "value") and type(role.value) is str and role.value in VALID_ROLES:
        return role.value
    raise AgentTelemetryValidationError()


def _validate_observed_at(observed_at: object) -> datetime:
    """Normalize timestamp to aware UTC with single utcoffset callback."""
    if type(observed_at) is not datetime:
        raise AgentTelemetryValidationError()
    try:
        offset = observed_at.utcoffset()
    except Exception:
        raise AgentTelemetryValidationError() from None
    if offset is None:
        raise AgentTelemetryValidationError()
    try:
        return (observed_at.replace(tzinfo=None) - offset).replace(
            tzinfo=timezone.utc, fold=0
        )
    except Exception:
        raise AgentTelemetryValidationError() from None


@dataclass(frozen=True, slots=True)
class AgentTelemetry:
    """Immutable per-agent telemetry counters and bounds.

    Preserves unknown usage metrics as None (never fabricated as zero).
    Zero is valid and distinct from None only when explicitly supplied.
    """

    input_tokens: int | None = None
    output_tokens: int | None = None
    total_tokens: int | None = None
    context_tokens: int | None = None
    context_limit: int | None = None
    agent_count: int | None = None
    error_code: str | None = None

    def __post_init__(self) -> None:
        try:
            norm_input = (
                _validate_exact_int(
                    self.input_tokens, min_val=0, max_val=MAX_TOKEN_COUNT
                )
                if self.input_tokens is not None
                else None
            )
            norm_output = (
                _validate_exact_int(
                    self.output_tokens, min_val=0, max_val=MAX_TOKEN_COUNT
                )
                if self.output_tokens is not None
                else None
            )
            norm_total = (
                _validate_exact_int(
                    self.total_tokens, min_val=0, max_val=MAX_TOKEN_COUNT
                )
                if self.total_tokens is not None
                else None
            )
            norm_context = (
                _validate_exact_int(
                    self.context_tokens, min_val=0, max_val=MAX_TOKEN_COUNT
                )
                if self.context_tokens is not None
                else None
            )
            norm_limit = (
                _validate_exact_int(
                    self.context_limit, min_val=0, max_val=MAX_TOKEN_COUNT
                )
                if self.context_limit is not None
                else None
            )
            norm_agents = (
                _validate_exact_int(
                    self.agent_count, min_val=0, max_val=MAX_AGENT_COUNT
                )
                if self.agent_count is not None
                else None
            )
            norm_error_code = (
                _validate_error_code(self.error_code)
                if self.error_code is not None
                else None
            )

            # Cross-field total consistency only when all three are known
            if (
                norm_input is not None
                and norm_output is not None
                and norm_total is not None
            ):
                if norm_total != norm_input + norm_output:
                    raise AgentTelemetryValidationError()

            object.__setattr__(self, "input_tokens", norm_input)
            object.__setattr__(self, "output_tokens", norm_output)
            object.__setattr__(self, "total_tokens", norm_total)
            object.__setattr__(self, "context_tokens", norm_context)
            object.__setattr__(self, "context_limit", norm_limit)
            object.__setattr__(self, "agent_count", norm_agents)
            object.__setattr__(self, "error_code", norm_error_code)
        except AgentTelemetryValidationError:
            raise
        except Exception:
            raise AgentTelemetryValidationError() from None

    def to_dict(self) -> dict[str, Any]:
        """Project telemetry into a dict, strictly preserving None for unknown fields."""
        return {
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "total_tokens": self.total_tokens,
            "context_tokens": self.context_tokens,
            "context_limit": self.context_limit,
            "agent_count": self.agent_count,
            "error_code": self.error_code,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> AgentTelemetry:
        """Construct AgentTelemetry from dictionary, rejecting foreign keys."""
        if type(data) is not dict:
            raise AgentTelemetryValidationError()
        allowed_keys = {
            "input_tokens",
            "output_tokens",
            "total_tokens",
            "context_tokens",
            "context_limit",
            "agent_count",
            "error_code",
        }
        if any(k not in allowed_keys for k in data):
            raise AgentTelemetryValidationError()
        return cls(
            input_tokens=data.get("input_tokens"),
            output_tokens=data.get("output_tokens"),
            total_tokens=data.get("total_tokens"),
            context_tokens=data.get("context_tokens"),
            context_limit=data.get("context_limit"),
            agent_count=data.get("agent_count"),
            error_code=data.get("error_code"),
        )


def normalize_telemetry(raw: Any) -> AgentTelemetry | None:
    """Normalize raw telemetry data into an AgentTelemetry instance or None."""
    if raw is None:
        return None
    if type(raw) is AgentTelemetry:
        return raw
    if type(raw) is dict:
        return AgentTelemetry.from_dict(raw)
    raise AgentTelemetryValidationError()


@dataclass(frozen=True, slots=True)
class AgentJobEvent:
    """Immutable bounded runtime event DTO for an AgentJob."""

    sequence: int
    job_id: UUID
    role: str
    kind: AgentJobEventKind
    observed_at: datetime
    status: AgentJobStatus = None  # type: ignore[assignment]
    telemetry: AgentTelemetry | None = None
    error_code: str | None = None

    def __post_init__(self) -> None:
        try:
            norm_seq = _validate_exact_int(
                self.sequence, min_val=0, max_val=MAX_SEQUENCE
            )
            norm_job_id = _validate_job_id(self.job_id)
            norm_role = _validate_role(self.role)

            # Kind validation
            if type(self.kind) is str:
                if self.kind not in VALID_EVENT_KINDS:
                    raise AgentTelemetryValidationError()
                norm_kind = AgentJobEventKind(self.kind)
            elif type(self.kind) is AgentJobEventKind:
                norm_kind = self.kind
            else:
                raise AgentTelemetryValidationError()

            # Status validation and derivation
            expected_status = KIND_TO_STATUS[norm_kind]
            if self.status is None:
                norm_status = expected_status
            elif type(self.status) is str:
                if self.status not in VALID_JOB_STATUSES:
                    raise AgentTelemetryValidationError()
                norm_status = AgentJobStatus(self.status)
            elif type(self.status) is AgentJobStatus:
                norm_status = self.status
            else:
                raise AgentTelemetryValidationError()

            if norm_status != expected_status:
                raise AgentTelemetryValidationError()

            norm_observed_at = _validate_observed_at(self.observed_at)

            # Telemetry validation
            if (
                self.telemetry is not None
                and type(self.telemetry) is not AgentTelemetry
            ):
                raise AgentTelemetryValidationError()

            # Error code validation
            norm_error_code: str | None = None
            if self.error_code is not None:
                norm_error_code = _validate_error_code(self.error_code)
                if norm_kind not in (
                    AgentJobEventKind.FAILED,
                    AgentJobEventKind.CANCELLED,
                ):
                    raise AgentTelemetryValidationError()

            object.__setattr__(self, "sequence", norm_seq)
            object.__setattr__(self, "job_id", norm_job_id)
            object.__setattr__(self, "role", norm_role)
            object.__setattr__(self, "kind", norm_kind)
            object.__setattr__(self, "status", norm_status)
            object.__setattr__(self, "observed_at", norm_observed_at)
            object.__setattr__(self, "telemetry", self.telemetry)
            object.__setattr__(self, "error_code", norm_error_code)
        except AgentTelemetryValidationError:
            raise
        except Exception:
            raise AgentTelemetryValidationError() from None

    def to_dict(self) -> dict[str, Any]:
        """Serialize event to a plain dictionary projection."""
        return {
            "sequence": self.sequence,
            "job_id": str(self.job_id),
            "role": self.role,
            "kind": self.kind.value,
            "status": self.status.value,
            "observed_at": self.observed_at.isoformat(),
            "telemetry": (
                self.telemetry.to_dict() if self.telemetry is not None else None
            ),
            "error_code": self.error_code,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> AgentJobEvent:
        """Construct an AgentJobEvent from a dictionary projection."""
        if type(data) is not dict:
            raise AgentTelemetryValidationError()
        allowed_keys = {
            "sequence",
            "job_id",
            "role",
            "kind",
            "status",
            "observed_at",
            "telemetry",
            "error_code",
        }
        if any(k not in allowed_keys for k in data):
            raise AgentTelemetryValidationError()

        raw_telemetry = data.get("telemetry")
        telemetry_dto: AgentTelemetry | None = None
        if raw_telemetry is not None:
            telemetry_dto = normalize_telemetry(raw_telemetry)

        raw_observed_at = data.get("observed_at")
        if type(raw_observed_at) is str:
            try:
                observed_at_dt = datetime.fromisoformat(raw_observed_at)
            except Exception:
                raise AgentTelemetryValidationError() from None
        elif type(raw_observed_at) is datetime:
            observed_at_dt = raw_observed_at
        else:
            raise AgentTelemetryValidationError()

        raw_job_id = data.get("job_id")
        job_id_val = _validate_job_id(raw_job_id)

        return cls(
            sequence=data.get("sequence"),  # type: ignore[arg-type]
            job_id=job_id_val,
            role=data.get("role"),  # type: ignore[arg-type]
            kind=data.get("kind"),  # type: ignore[arg-type]
            status=data.get("status"),
            observed_at=observed_at_dt,
            telemetry=telemetry_dto,
            error_code=data.get("error_code"),
        )


def create_agent_job_event(
    *,
    sequence: int,
    job_id: UUID | str,
    role: str,
    kind: AgentJobEventKind | str,
    observed_at: datetime | str,
    status: AgentJobStatus | str | None = None,
    telemetry: AgentTelemetry | dict[str, Any] | None = None,
    error_code: str | None = None,
) -> AgentJobEvent:
    """Deterministic factory for normalized AgentJobEvent records."""
    norm_job_id = _validate_job_id(job_id)
    if type(observed_at) is str:
        try:
            norm_observed_at = datetime.fromisoformat(observed_at)
        except Exception:
            raise AgentTelemetryValidationError() from None
    elif type(observed_at) is datetime:
        norm_observed_at = observed_at
    else:
        raise AgentTelemetryValidationError()

    norm_telemetry = normalize_telemetry(telemetry)

    return AgentJobEvent(
        sequence=sequence,
        job_id=norm_job_id,
        role=role,
        kind=kind,  # type: ignore[arg-type]
        status=status,  # type: ignore[arg-type]
        observed_at=norm_observed_at,
        telemetry=norm_telemetry,
        error_code=error_code,
    )


def normalize_agent_job_event(raw: Any) -> AgentJobEvent:
    """Normalize raw event payload or instance into a validated AgentJobEvent."""
    if type(raw) is AgentJobEvent:
        return raw
    if type(raw) is dict:
        return AgentJobEvent.from_dict(raw)
    raise AgentTelemetryValidationError()


def replay_events(
    events: Sequence[AgentJobEvent],
    *,
    after_sequence: int | None = None,
    from_sequence: int | None = None,
    expected_job_id: UUID | str | None = None,
    allow_gaps: bool = False,
) -> tuple[AgentJobEvent, ...]:
    """Validate and filter an event sequence for reconnect consumers.

    Args:
        events: Ordered sequence of AgentJobEvent instances.
        after_sequence: Lower bound sequence number; events with sequence > after_sequence
            are returned. Mutually exclusive with from_sequence.
        from_sequence: Lower bound sequence number; events with sequence >= from_sequence
            are returned. Mutually exclusive with after_sequence.
        expected_job_id: Optional UUID to enforce all events belong to this job.
        allow_gaps: If False (default), enforces strictly contiguous sequences (prev + 1)
            and that the first replayed event immediately follows after_sequence/from_sequence.
            If True, permits sequence gaps while strictly rejecting duplicates and out-of-order events.

    Returns:
        A tuple of replayed AgentJobEvent instances in ascending sequence order.

    Raises:
        AgentTelemetryValidationError: If any parameter is invalid, events contain non-events,
            events have conflicting job_ids, sequences are duplicate or out of order,
            or sequence gaps exist when allow_gaps is False.
    """
    if isinstance(events, (str, bytes, bytearray, dict)):
        raise AgentTelemetryValidationError()
    try:
        event_tuple = tuple(events)
    except TypeError:
        raise AgentTelemetryValidationError() from None

    for e in event_tuple:
        if type(e) is not AgentJobEvent:
            raise AgentTelemetryValidationError()

    if type(allow_gaps) is not bool:
        raise AgentTelemetryValidationError()

    # Sequence filter parameter validation
    if after_sequence is not None and from_sequence is not None:
        raise AgentTelemetryValidationError()

    min_seq: int | None = None
    if after_sequence is not None:
        if type(after_sequence) is not int or isinstance(after_sequence, bool):
            raise AgentTelemetryValidationError()
        if after_sequence < 0 or after_sequence > MAX_SEQUENCE:
            raise AgentTelemetryValidationError()
        min_seq = after_sequence + 1
    elif from_sequence is not None:
        if type(from_sequence) is not int or isinstance(from_sequence, bool):
            raise AgentTelemetryValidationError()
        if from_sequence < 0 or from_sequence > MAX_SEQUENCE:
            raise AgentTelemetryValidationError()
        min_seq = from_sequence

    norm_expected_job_id: UUID | None = None
    if expected_job_id is not None:
        norm_expected_job_id = _validate_job_id(expected_job_id)

    if not event_tuple:
        return ()

    target_job_id = (
        norm_expected_job_id
        if norm_expected_job_id is not None
        else event_tuple[0].job_id
    )
    for e in event_tuple:
        if e.job_id != target_job_id:
            raise AgentTelemetryValidationError()

    # Monotonicity, duplication, and contiguity checks
    for i in range(len(event_tuple)):
        curr_seq = event_tuple[i].sequence
        if i > 0:
            prev_seq = event_tuple[i - 1].sequence
            if curr_seq == prev_seq:
                raise AgentTelemetryValidationError()
            if curr_seq < prev_seq:
                raise AgentTelemetryValidationError()
            if not allow_gaps and curr_seq != prev_seq + 1:
                raise AgentTelemetryValidationError()

    # Apply reconnect filter
    if min_seq is None:
        replayed = event_tuple
    else:
        replayed = tuple(e for e in event_tuple if e.sequence >= min_seq)

    if not allow_gaps and replayed and min_seq is not None:
        if replayed[0].sequence != min_seq:
            raise AgentTelemetryValidationError()

    return replayed


@dataclass(frozen=True, slots=True)
class AgentJobEventReplayer:
    """Helper for reconnect consumers to buffer and replay ordered events."""

    events: tuple[AgentJobEvent, ...]
    job_id: UUID

    @classmethod
    def from_events(
        cls,
        events: Sequence[AgentJobEvent],
        *,
        expected_job_id: UUID | str | None = None,
        allow_gaps: bool = False,
    ) -> AgentJobEventReplayer:
        """Create a replayer from an initial event sequence."""
        verified = replay_events(
            events,
            expected_job_id=expected_job_id,
            allow_gaps=allow_gaps,
        )
        if not verified:
            if expected_job_id is not None:
                jid = _validate_job_id(expected_job_id)
            else:
                raise AgentTelemetryValidationError()
        else:
            jid = verified[0].job_id
        return cls(events=verified, job_id=jid)

    def replay_after(
        self,
        after_sequence: int = 0,
        *,
        allow_gaps: bool = False,
    ) -> tuple[AgentJobEvent, ...]:
        """Replay events occurring strictly after sequence."""
        return replay_events(
            self.events,
            after_sequence=after_sequence,
            expected_job_id=self.job_id,
            allow_gaps=allow_gaps,
        )

    def replay_from(
        self,
        from_sequence: int = 0,
        *,
        allow_gaps: bool = False,
    ) -> tuple[AgentJobEvent, ...]:
        """Replay events occurring from sequence onwards."""
        return replay_events(
            self.events,
            from_sequence=from_sequence,
            expected_job_id=self.job_id,
            allow_gaps=allow_gaps,
        )
