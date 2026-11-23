"""Tests for immutable bounded AgentJob event and per-agent telemetry contracts."""

from __future__ import annotations

from dataclasses import FrozenInstanceError, is_dataclass
from datetime import datetime, timedelta, timezone, tzinfo
import traceback
from typing import Any
from uuid import UUID, uuid4

import pytest

import saraswati_api.ai as ai_module
from saraswati_api.ai.agent_telemetry import (
    AGENT_TELEMETRY_VALIDATION_ERROR_MESSAGE,
    AgentJobEvent,
    AgentJobEventKind,
    AgentJobEventReplayer,
    AgentJobStatus,
    AgentTelemetry,
    AgentTelemetryValidationError,
    KIND_TO_STATUS,
    MAX_AGENT_COUNT,
    MAX_ERROR_CODE_LENGTH,
    MAX_SEQUENCE,
    MAX_TOKEN_COUNT,
    TERMINAL_KINDS,
    VALID_EVENT_KINDS,
    VALID_JOB_STATUSES,
    VALID_ROLES,
    create_agent_job_event,
    normalize_agent_job_event,
    normalize_telemetry,
    replay_events,
)
import saraswati_api.ai.agent_telemetry as telemetry_mod
from saraswati_api.ai.learning_roles import LearningRole


class RaisingInt(int):
    """Subclass of int whose operators raise to ensure rejection before coercion."""

    def __add__(self, other: object) -> int:
        raise AssertionError("Operator __add__ called on RaisingInt")

    def __radd__(self, other: object) -> int:
        raise AssertionError("Operator __radd__ called on RaisingInt")

    def __sub__(self, other: object) -> int:
        raise AssertionError("Operator __sub__ called on RaisingInt")

    def __rsub__(self, other: object) -> int:
        raise AssertionError("Operator __rsub__ called on RaisingInt")

    def __ge__(self, other: object) -> bool:
        raise AssertionError("Comparison __ge__ called on RaisingInt")

    def __gt__(self, other: object) -> bool:
        raise AssertionError("Comparison __gt__ called on RaisingInt")

    def __le__(self, other: object) -> bool:
        raise AssertionError("Comparison __le__ called on RaisingInt")

    def __lt__(self, other: object) -> bool:
        raise AssertionError("Comparison __lt__ called on RaisingInt")

    def __int__(self) -> int:
        raise AssertionError("Conversion __int__ called on RaisingInt")


class ForeignUUID(UUID):
    """UUID subclass to test strict type rejection."""
    pass


class ForeignTimestamp(datetime):
    """datetime subclass to test strict type rejection."""
    pass


_VALID_JOB_ID = UUID("12345678-1234-5678-1234-567812345678")
_VALID_DT = datetime(2026, 11, 22, 12, 0, 0, tzinfo=timezone.utc)


# =============================================================================
# 1. Public Exports and Dataclass Shapes
# =============================================================================


def test_public_exports_and_shapes() -> None:
    """Verify dataclass shapes, slots, exception inheritance, and module exports."""
    # Dataclass shapes
    assert is_dataclass(AgentTelemetry)
    assert hasattr(AgentTelemetry, "__slots__")
    assert not hasattr(AgentTelemetry(), "__dict__")

    assert is_dataclass(AgentJobEvent)
    assert hasattr(AgentJobEvent, "__slots__")
    sample_event = AgentJobEvent(
        sequence=1,
        job_id=_VALID_JOB_ID,
        role="planner",
        kind=AgentJobEventKind.QUEUED,
        observed_at=_VALID_DT,
    )
    assert not hasattr(sample_event, "__dict__")

    assert is_dataclass(AgentJobEventReplayer)
    assert hasattr(AgentJobEventReplayer, "__slots__")

    # Exception hierarchy & properties
    assert issubclass(AgentTelemetryValidationError, ValueError)
    val_err = AgentTelemetryValidationError()
    assert str(val_err) == AGENT_TELEMETRY_VALIDATION_ERROR_MESSAGE
    assert val_err.args == (AGENT_TELEMETRY_VALIDATION_ERROR_MESSAGE,)
    assert (
        repr(val_err)
        == f"AgentTelemetryValidationError({AGENT_TELEMETRY_VALIDATION_ERROR_MESSAGE!r})"
    )

    # Public exports from telemetry module
    for name in telemetry_mod.__all__:
        assert hasattr(telemetry_mod, name), f"Missing export {name} in agent_telemetry"

    # Explicit exports from ai/__init__.py
    expected_ai_exports = [
        "AgentJobEvent",
        "AgentJobEventKind",
        "AgentJobStatus",
        "AgentTelemetry",
        "AgentTelemetryValidationError",
        "create_agent_job_event",
        "normalize_agent_job_event",
        "normalize_telemetry",
        "replay_events",
    ]
    for name in expected_ai_exports:
        assert hasattr(ai_module, name), f"Missing export {name} in ai package"
        assert name in ai_module.__all__


# =============================================================================
# 2. Canary & Error Text Redaction
# =============================================================================


def test_validation_error_ignores_caller_arguments_and_canaries() -> None:
    """Ensure arbitrary caller arguments or secrets are never leaked in error text."""
    canary = "SUPER_SECRET_CANARY_TOKEN_98765"
    err = AgentTelemetryValidationError(canary, "extra", secret=12345)
    assert canary not in str(err)
    assert canary not in repr(err)
    assert canary not in str(err.args)
    assert str(err) == AGENT_TELEMETRY_VALIDATION_ERROR_MESSAGE
    assert err.args == (AGENT_TELEMETRY_VALIDATION_ERROR_MESSAGE,)


def test_invalid_error_code_does_not_leak_canary() -> None:
    """Ensure invalid error code contents are never echoed or leaked in exceptions."""
    canary = "SUPER_SECRET_CANARY_ERROR_CODE"
    with pytest.raises(AgentTelemetryValidationError) as exc_info:
        AgentTelemetry(error_code=canary)
    assert canary not in str(exc_info.value)
    assert canary not in repr(exc_info.value)
    assert canary not in "".join(traceback.format_exception(exc_info.value))

    with pytest.raises(AgentTelemetryValidationError) as exc_info2:
        AgentJobEvent(
            sequence=1,
            job_id=_VALID_JOB_ID,
            role="planner",
            kind=AgentJobEventKind.FAILED,
            observed_at=_VALID_DT,
            error_code=canary,
        )
    assert canary not in str(exc_info2.value)
    assert canary not in repr(exc_info2.value)
    assert canary not in "".join(traceback.format_exception(exc_info2.value))


# =============================================================================
# 3. Timezone Validation and Hostile tzinfo Redaction
# =============================================================================


def test_aware_utc_normalization_and_offsets() -> None:
    """Verify datetime with non-UTC offset is normalized to aware UTC."""
    offset_tz = timezone(timedelta(hours=5, minutes=30))
    dt_with_offset = datetime(2026, 11, 22, 17, 30, 0, tzinfo=offset_tz)
    event = AgentJobEvent(
        sequence=1,
        job_id=_VALID_JOB_ID,
        role="planner",
        kind=AgentJobEventKind.RUNNING,
        observed_at=dt_with_offset,
    )
    assert event.observed_at == _VALID_DT
    assert event.observed_at.tzinfo == timezone.utc
    assert event.observed_at.fold == 0


def test_naive_datetime_rejected() -> None:
    """Naive datetime without tzinfo is rejected."""
    naive_dt = datetime(2026, 11, 22, 12, 0, 0)
    with pytest.raises(AgentTelemetryValidationError):
        AgentJobEvent(
            sequence=1,
            job_id=_VALID_JOB_ID,
            role="planner",
            kind=AgentJobEventKind.QUEUED,
            observed_at=naive_dt,
        )


def test_datetime_subclass_rejected() -> None:
    """Datetime subclass is rejected before calling its methods."""
    foreign_dt = ForeignTimestamp(2026, 11, 22, 12, 0, 0, tzinfo=timezone.utc)
    with pytest.raises(AgentTelemetryValidationError):
        AgentJobEvent(
            sequence=1,
            job_id=_VALID_JOB_ID,
            role="planner",
            kind=AgentJobEventKind.QUEUED,
            observed_at=foreign_dt,
        )


def test_hostile_tzinfo_callback_redaction() -> None:
    """Hostile timezone callback raising an exception does not leak canary."""
    canary = "HOSTILE_TIMEZONE_CALLBACK_CANARY_42"

    class FailingTz(tzinfo):
        def utcoffset(self, dt: datetime | None) -> timedelta:
            raise RuntimeError(canary)

    bad_dt = datetime(2026, 11, 22, 12, 0, 0, tzinfo=FailingTz())
    with pytest.raises(AgentTelemetryValidationError) as exc_info:
        AgentJobEvent(
            sequence=1,
            job_id=_VALID_JOB_ID,
            role="planner",
            kind=AgentJobEventKind.QUEUED,
            observed_at=bad_dt,
        )
    assert canary not in "".join(traceback.format_exception(exc_info.value))
    assert canary not in str(exc_info.value)
    assert canary not in repr(exc_info.value)


def test_timezone_callback_called_only_once() -> None:
    """Ensure utcoffset is evaluated only once to prevent variable tzinfo exploits."""
    class VariableTz(tzinfo):
        calls = 0

        def utcoffset(self, dt: datetime | None) -> timedelta | None:
            self.calls += 1
            return timedelta(hours=2) if self.calls == 1 else None

    tz = VariableTz()
    dt = datetime(2026, 11, 22, 14, 0, 0, tzinfo=tz)
    event = AgentJobEvent(
        sequence=1,
        job_id=_VALID_JOB_ID,
        role="teacher",
        kind=AgentJobEventKind.RUNNING,
        observed_at=dt,
    )
    assert tz.calls == 1
    assert event.observed_at == _VALID_DT


# =============================================================================
# 4. Event States, Closed Kinds, and Status Consistency
# =============================================================================


@pytest.mark.parametrize(
    "kind,expected_status",
    [
        (AgentJobEventKind.QUEUED, AgentJobStatus.QUEUED),
        (AgentJobEventKind.RUNNING, AgentJobStatus.RUNNING),
        (AgentJobEventKind.PROGRESS, AgentJobStatus.RUNNING),
        (AgentJobEventKind.COMPLETED, AgentJobStatus.COMPLETED),
        (AgentJobEventKind.FAILED, AgentJobStatus.FAILED),
        (AgentJobEventKind.CANCELLED, AgentJobStatus.CANCELLED),
    ],
)
def test_all_closed_event_kinds_and_status_derivation(
    kind: AgentJobEventKind, expected_status: AgentJobStatus
) -> None:
    """Verify each closed event kind maps to the correct lifecycle status."""
    # Constructed with enum
    event = AgentJobEvent(
        sequence=1,
        job_id=_VALID_JOB_ID,
        role="planner",
        kind=kind,
        observed_at=_VALID_DT,
    )
    assert event.kind == kind
    assert event.status == expected_status

    # Constructed with string literal
    event_str = AgentJobEvent(
        sequence=1,
        job_id=_VALID_JOB_ID,
        role="planner",
        kind=kind.value,  # type: ignore[arg-type]
        observed_at=_VALID_DT,
    )
    assert event_str.kind == kind
    assert event_str.status == expected_status

    # Explicit matching status accepted
    event_explicit = AgentJobEvent(
        sequence=1,
        job_id=_VALID_JOB_ID,
        role="planner",
        kind=kind,
        status=expected_status,
        observed_at=_VALID_DT,
    )
    assert event_explicit.status == expected_status


@pytest.mark.parametrize(
    "kind,mismatched_status",
    [
        (AgentJobEventKind.QUEUED, AgentJobStatus.RUNNING),
        (AgentJobEventKind.RUNNING, AgentJobStatus.COMPLETED),
        (AgentJobEventKind.PROGRESS, AgentJobStatus.COMPLETED),
        (AgentJobEventKind.PROGRESS, AgentJobStatus.QUEUED),
        (AgentJobEventKind.COMPLETED, AgentJobStatus.RUNNING),
        (AgentJobEventKind.FAILED, AgentJobStatus.RUNNING),
        (AgentJobEventKind.CANCELLED, AgentJobStatus.RUNNING),
    ],
)
def test_mismatched_status_rejected(
    kind: AgentJobEventKind, mismatched_status: AgentJobStatus
) -> None:
    """Explicit status that contradicts kind must be rejected."""
    with pytest.raises(AgentTelemetryValidationError):
        AgentJobEvent(
            sequence=1,
            job_id=_VALID_JOB_ID,
            role="planner",
            kind=kind,
            status=mismatched_status,
            observed_at=_VALID_DT,
        )


def test_invalid_kind_and_status_rejected() -> None:
    """Unknown kind or status strings/types are rejected."""
    with pytest.raises(AgentTelemetryValidationError):
        AgentJobEvent(
            sequence=1,
            job_id=_VALID_JOB_ID,
            role="planner",
            kind="started",  # type: ignore[arg-type]
            observed_at=_VALID_DT,
        )

    with pytest.raises(AgentTelemetryValidationError):
        AgentJobEvent(
            sequence=1,
            job_id=_VALID_JOB_ID,
            role="planner",
            kind=AgentJobEventKind.RUNNING,
            status="paused",  # type: ignore[arg-type]
            observed_at=_VALID_DT,
        )


@pytest.mark.parametrize("role", ["planner", "prober", "teacher", "assessor"])
def test_valid_roles_accepted(role: str) -> None:
    """All educational subagent roles are accepted."""
    event = AgentJobEvent(
        sequence=1,
        job_id=_VALID_JOB_ID,
        role=role,
        kind=AgentJobEventKind.RUNNING,
        observed_at=_VALID_DT,
    )
    assert event.role == role


def test_learning_role_enum_accepted() -> None:
    """LearningRole enum instance is accepted and normalized to string value."""
    event = AgentJobEvent(
        sequence=1,
        job_id=_VALID_JOB_ID,
        role=LearningRole.TEACHER,  # type: ignore[arg-type]
        kind=AgentJobEventKind.RUNNING,
        observed_at=_VALID_DT,
    )
    assert event.role == "teacher"


def test_invalid_role_rejected() -> None:
    """Unknown or invalid role is rejected."""
    with pytest.raises(AgentTelemetryValidationError):
        AgentJobEvent(
            sequence=1,
            job_id=_VALID_JOB_ID,
            role="coordinator",
            kind=AgentJobEventKind.RUNNING,
            observed_at=_VALID_DT,
        )

    with pytest.raises(AgentTelemetryValidationError):
        AgentJobEvent(
            sequence=1,
            job_id=_VALID_JOB_ID,
            role=123,  # type: ignore[arg-type]
            kind=AgentJobEventKind.RUNNING,
            observed_at=_VALID_DT,
        )


# =============================================================================
# 5. Telemetry: Unknown vs Zero & Strict Types/Bounds
# =============================================================================


def test_unknown_vs_zero_distinct_in_telemetry() -> None:
    """Unknown fields must remain None, never fabricated as zero."""
    # All omitted -> None
    t_none = AgentTelemetry()
    assert t_none.input_tokens is None
    assert t_none.output_tokens is None
    assert t_none.total_tokens is None
    assert t_none.context_tokens is None
    assert t_none.context_limit is None
    assert t_none.agent_count is None
    assert t_none.error_code is None

    # Explicit 0 -> 0
    t_zero = AgentTelemetry(
        input_tokens=0,
        output_tokens=0,
        total_tokens=0,
        context_tokens=0,
        context_limit=0,
        agent_count=0,
    )
    assert t_zero.input_tokens == 0
    assert t_zero.output_tokens == 0
    assert t_zero.total_tokens == 0
    assert t_zero.context_tokens == 0
    assert t_zero.context_limit == 0
    assert t_zero.agent_count == 0


@pytest.mark.parametrize(
    "field_name",
    [
        "input_tokens",
        "output_tokens",
        "total_tokens",
        "context_tokens",
        "context_limit",
        "agent_count",
    ],
)
def test_bool_rejected_for_integer_fields(field_name: str) -> None:
    """Boolean values (subclass of int) must be strictly rejected."""
    with pytest.raises(AgentTelemetryValidationError):
        AgentTelemetry(**{field_name: True})
    with pytest.raises(AgentTelemetryValidationError):
        AgentTelemetry(**{field_name: False})


@pytest.mark.parametrize(
    "field_name",
    [
        "input_tokens",
        "output_tokens",
        "total_tokens",
        "context_tokens",
        "context_limit",
        "agent_count",
    ],
)
def test_int_subclass_rejected_without_operator_call(field_name: str) -> None:
    """Integer subclass (RaisingInt) must be rejected by exact type check."""
    raising_val = RaisingInt(1)
    with pytest.raises(AgentTelemetryValidationError):
        AgentTelemetry(**{field_name: raising_val})


@pytest.mark.parametrize(
    "field_name",
    [
        "input_tokens",
        "output_tokens",
        "total_tokens",
        "context_tokens",
        "context_limit",
        "agent_count",
    ],
)
def test_negative_values_rejected(field_name: str) -> None:
    """Negative values violate non-negative bounds."""
    with pytest.raises(AgentTelemetryValidationError):
        AgentTelemetry(**{field_name: -1})


def test_token_and_agent_bounds() -> None:
    """Values exceeding finite bounds are rejected."""
    with pytest.raises(AgentTelemetryValidationError):
        AgentTelemetry(input_tokens=MAX_TOKEN_COUNT + 1)
    with pytest.raises(AgentTelemetryValidationError):
        AgentTelemetry(agent_count=MAX_AGENT_COUNT + 1)

    # Upper boundary is accepted
    t_bound = AgentTelemetry(
        input_tokens=MAX_TOKEN_COUNT,
        output_tokens=0,
        total_tokens=MAX_TOKEN_COUNT,
        agent_count=MAX_AGENT_COUNT,
    )
    assert t_bound.input_tokens == MAX_TOKEN_COUNT
    assert t_bound.agent_count == MAX_AGENT_COUNT


# =============================================================================
# 6. Cross-Field Total Consistency (Only When All Values Known)
# =============================================================================


def test_cross_field_total_consistency_when_all_known() -> None:
    """total_tokens == input_tokens + output_tokens must hold when all three are known."""
    # Valid totals
    t1 = AgentTelemetry(input_tokens=100, output_tokens=50, total_tokens=150)
    assert t1.total_tokens == 150

    t2 = AgentTelemetry(input_tokens=0, output_tokens=0, total_tokens=0)
    assert t2.total_tokens == 0

    # Inconsistent total
    with pytest.raises(AgentTelemetryValidationError):
        AgentTelemetry(input_tokens=100, output_tokens=50, total_tokens=149)
    with pytest.raises(AgentTelemetryValidationError):
        AgentTelemetry(input_tokens=100, output_tokens=50, total_tokens=151)


def test_cross_field_total_consistency_skipped_when_any_unknown() -> None:
    """Cross-field check is NOT enforced if any of input/output/total is None."""
    # Unknown output_tokens
    t1 = AgentTelemetry(input_tokens=100, output_tokens=None, total_tokens=50)
    assert t1.input_tokens == 100
    assert t1.output_tokens is None
    assert t1.total_tokens == 50

    # Unknown input_tokens
    t2 = AgentTelemetry(input_tokens=None, output_tokens=200, total_tokens=150)
    assert t2.input_tokens is None
    assert t2.output_tokens == 200
    assert t2.total_tokens == 150

    # Unknown total_tokens
    t3 = AgentTelemetry(input_tokens=100, output_tokens=200, total_tokens=None)
    assert t3.input_tokens == 100
    assert t3.output_tokens == 200
    assert t3.total_tokens is None


# =============================================================================
# 7. Bounded Error Code Validation and Rules
# =============================================================================


@pytest.mark.parametrize(
    "valid_code",
    [
        "deadline_exceeded",
        "turn_budget_exhausted",
        "provider_unavailable",
        "timeout",
        "cancelled_by_user",
        "a.b_c-1",
        "x" * 64,
    ],
)
def test_valid_error_codes_accepted(valid_code: str) -> None:
    """Valid identifiers matching regex and length bound are accepted."""
    t = AgentTelemetry(error_code=valid_code)
    assert t.error_code == valid_code

    event_failed = AgentJobEvent(
        sequence=1,
        job_id=_VALID_JOB_ID,
        role="prober",
        kind=AgentJobEventKind.FAILED,
        observed_at=_VALID_DT,
        error_code=valid_code,
    )
    assert event_failed.error_code == valid_code

    event_cancelled = AgentJobEvent(
        sequence=1,
        job_id=_VALID_JOB_ID,
        role="prober",
        kind=AgentJobEventKind.CANCELLED,
        observed_at=_VALID_DT,
        error_code=valid_code,
    )
    assert event_cancelled.error_code == valid_code


@pytest.mark.parametrize(
    "invalid_code",
    [
        "",
        "UPPERCASE",
        "has space",
        "invalid@char",
        "slash/error",
        "x" * 65,
        123,
        True,
    ],
)
def test_invalid_error_codes_rejected(invalid_code: Any) -> None:
    """Invalid error code formats or non-strings are rejected."""
    with pytest.raises(AgentTelemetryValidationError):
        AgentTelemetry(error_code=invalid_code)


@pytest.mark.parametrize(
    "non_error_kind",
    [
        AgentJobEventKind.QUEUED,
        AgentJobEventKind.RUNNING,
        AgentJobEventKind.PROGRESS,
        AgentJobEventKind.COMPLETED,
    ],
)
def test_error_code_forbidden_on_non_error_events(
    non_error_kind: AgentJobEventKind,
) -> None:
    """Error code cannot be attached to queued, running, progress, or completed events."""
    with pytest.raises(AgentTelemetryValidationError):
        AgentJobEvent(
            sequence=1,
            job_id=_VALID_JOB_ID,
            role="teacher",
            kind=non_error_kind,
            observed_at=_VALID_DT,
            error_code="deadline_exceeded",
        )


# =============================================================================
# 8. Serialization, Projection, and Normalization
# =============================================================================


def test_telemetry_serialization_preserves_none_and_zero() -> None:
    """Serialization preserves None as None and 0 as 0."""
    t = AgentTelemetry(input_tokens=None, output_tokens=0, total_tokens=10)
    data = t.to_dict()
    assert data["input_tokens"] is None
    assert data["output_tokens"] == 0
    assert data["total_tokens"] == 10

    # Deserialization from dictionary
    recovered = AgentTelemetry.from_dict(data)
    assert recovered == t
    assert recovered.input_tokens is None
    assert recovered.output_tokens == 0


def test_telemetry_from_dict_rejects_foreign_keys() -> None:
    """Foreign or unknown keys in telemetry dictionaries are rejected."""
    with pytest.raises(AgentTelemetryValidationError):
        AgentTelemetry.from_dict({"input_tokens": 10, "unknown_field": "disallowed"})


def test_event_serialization_and_deserialization_roundtrip() -> None:
    """Event serialization to dictionary and recovery via from_dict and normalization."""
    telemetry = AgentTelemetry(input_tokens=100, output_tokens=50, total_tokens=150)
    event = AgentJobEvent(
        sequence=5,
        job_id=_VALID_JOB_ID,
        role="planner",
        kind=AgentJobEventKind.PROGRESS,
        observed_at=_VALID_DT,
        telemetry=telemetry,
    )
    payload = event.to_dict()
    assert payload["sequence"] == 5
    assert payload["job_id"] == str(_VALID_JOB_ID)
    assert payload["role"] == "planner"
    assert payload["kind"] == "progress"
    assert payload["status"] == "running"
    assert payload["observed_at"] == _VALID_DT.isoformat()
    assert payload["telemetry"] == telemetry.to_dict()
    assert payload["error_code"] is None

    # Recover via from_dict
    recovered = AgentJobEvent.from_dict(payload)
    assert recovered == event

    # Recover via normalize_agent_job_event
    normalized = normalize_agent_job_event(payload)
    assert normalized == event

    # Normalize already-valid instance
    assert normalize_agent_job_event(event) is event


def test_event_from_dict_rejects_foreign_keys() -> None:
    """Extra keys in event dictionary are strictly rejected."""
    payload = {
        "sequence": 1,
        "job_id": str(_VALID_JOB_ID),
        "role": "planner",
        "kind": "queued",
        "status": "queued",
        "observed_at": _VALID_DT.isoformat(),
        "telemetry": None,
        "error_code": None,
        "foreign_key": "injected",
    }
    with pytest.raises(AgentTelemetryValidationError):
        AgentJobEvent.from_dict(payload)


def test_create_agent_job_event_helper() -> None:
    """create_agent_job_event factory parses strings and normalizes correctly."""
    event = create_agent_job_event(
        sequence=1,
        job_id=str(_VALID_JOB_ID),
        role="assessor",
        kind="progress",
        observed_at="2026-11-22T12:00:00+00:00",
        telemetry={"input_tokens": 10},
    )
    assert event.sequence == 1
    assert event.job_id == _VALID_JOB_ID
    assert event.role == "assessor"
    assert event.kind == AgentJobEventKind.PROGRESS
    assert event.status == AgentJobStatus.RUNNING
    assert event.observed_at == _VALID_DT
    assert event.telemetry == AgentTelemetry(input_tokens=10)


def test_normalize_telemetry_helper() -> None:
    """normalize_telemetry handles None, instance, and dict inputs."""
    assert normalize_telemetry(None) is None
    t = AgentTelemetry(input_tokens=5)
    assert normalize_telemetry(t) is t
    assert normalize_telemetry({"input_tokens": 5}) == t

    with pytest.raises(AgentTelemetryValidationError):
        normalize_telemetry(12345)


# =============================================================================
# 9. Immutability and Attribute Protection
# =============================================================================


def test_telemetry_immutability() -> None:
    """AgentTelemetry instances cannot be mutated."""
    t = AgentTelemetry(input_tokens=10)
    with pytest.raises(FrozenInstanceError):
        t.input_tokens = 20  # type: ignore[misc]
    with pytest.raises(FrozenInstanceError):
        del t.input_tokens  # type: ignore[misc]
    with pytest.raises((FrozenInstanceError, AttributeError, TypeError)):
        t.extra = 1  # type: ignore[attr-defined]


def test_event_immutability() -> None:
    """AgentJobEvent instances cannot be mutated."""
    event = AgentJobEvent(
        sequence=1,
        job_id=_VALID_JOB_ID,
        role="planner",
        kind=AgentJobEventKind.QUEUED,
        observed_at=_VALID_DT,
    )
    with pytest.raises(FrozenInstanceError):
        event.sequence = 2  # type: ignore[misc]
    with pytest.raises(FrozenInstanceError):
        event.kind = AgentJobEventKind.RUNNING  # type: ignore[misc]
    with pytest.raises(FrozenInstanceError):
        del event.role  # type: ignore[misc]
    with pytest.raises((FrozenInstanceError, AttributeError, TypeError)):
        event.extra_attr = "forbidden"  # type: ignore[attr-defined]


# =============================================================================
# 10. Sequence & Replay Behavior
# =============================================================================


def _build_event(seq: int, job_id: UUID = _VALID_JOB_ID) -> AgentJobEvent:
    return AgentJobEvent(
        sequence=seq,
        job_id=job_id,
        role="planner",
        kind=AgentJobEventKind.PROGRESS,
        observed_at=_VALID_DT,
    )


def test_replay_events_contiguous_success() -> None:
    """Replay contiguous sequences with after_sequence and from_sequence filtering."""
    events = [_build_event(1), _build_event(2), _build_event(3), _build_event(4)]

    # after_sequence=0 returns all events
    r0 = replay_events(events, after_sequence=0)
    assert len(r0) == 4
    assert [e.sequence for e in r0] == [1, 2, 3, 4]

    # after_sequence=2 returns events > 2
    r2 = replay_events(events, after_sequence=2)
    assert len(r2) == 2
    assert [e.sequence for e in r2] == [3, 4]

    # after_sequence=4 returns empty tuple (consumer is up-to-date)
    r4 = replay_events(events, after_sequence=4)
    assert r4 == ()

    # from_sequence=3 returns events >= 3
    rf3 = replay_events(events, from_sequence=3)
    assert [e.sequence for e in rf3] == [3, 4]

    # Empty input returns empty tuple
    assert replay_events(()) == ()


def test_replay_events_duplicate_sequence_rejected() -> None:
    """Duplicate sequence numbers must be rejected."""
    events = [_build_event(1), _build_event(2), _build_event(2), _build_event(3)]
    with pytest.raises(AgentTelemetryValidationError):
        replay_events(events)


def test_replay_events_out_of_order_rejected() -> None:
    """Out-of-order sequence numbers must be rejected."""
    events = [_build_event(1), _build_event(3), _build_event(2)]
    with pytest.raises(AgentTelemetryValidationError):
        replay_events(events)


def test_replay_events_gap_handling() -> None:
    """Sequence gaps rejected when allow_gaps=False, accepted when allow_gaps=True."""
    # Internal gap (missing 2)
    gap_events = [_build_event(1), _build_event(3), _build_event(4)]
    with pytest.raises(AgentTelemetryValidationError):
        replay_events(gap_events, allow_gaps=False)

    replayed = replay_events(gap_events, allow_gaps=True)
    assert [e.sequence for e in replayed] == [1, 3, 4]

    # Reconnect boundary gap: after_sequence=1, but buffer starts at 3 (event 2 dropped)
    buffer_events = [_build_event(3), _build_event(4)]
    with pytest.raises(AgentTelemetryValidationError):
        replay_events(buffer_events, after_sequence=1, allow_gaps=False)

    replayed_buf = replay_events(buffer_events, after_sequence=1, allow_gaps=True)
    assert [e.sequence for e in replayed_buf] == [3, 4]


def test_replay_events_cross_job_rejection() -> None:
    """Mixing events from multiple job_ids or mismatching expected_job_id raises."""
    other_job_id = uuid4()
    mixed = [_build_event(1, _VALID_JOB_ID), _build_event(2, other_job_id)]
    with pytest.raises(AgentTelemetryValidationError):
        replay_events(mixed)

    # expected_job_id mismatch
    with pytest.raises(AgentTelemetryValidationError):
        replay_events([_build_event(1, _VALID_JOB_ID)], expected_job_id=other_job_id)


def test_replay_events_strict_parameter_types() -> None:
    """Replay parameter types must be strictly validated against bool and subclasses."""
    events = [_build_event(1), _build_event(2)]

    # bool rejected for after_sequence / from_sequence
    with pytest.raises(AgentTelemetryValidationError):
        replay_events(events, after_sequence=True)  # type: ignore[arg-type]
    with pytest.raises(AgentTelemetryValidationError):
        replay_events(events, from_sequence=False)  # type: ignore[arg-type]

    # RaisingInt rejected
    with pytest.raises(AgentTelemetryValidationError):
        replay_events(events, after_sequence=RaisingInt(1))

    # Negative after_sequence rejected
    with pytest.raises(AgentTelemetryValidationError):
        replay_events(events, after_sequence=-1)

    # allow_gaps must be exact bool
    with pytest.raises(AgentTelemetryValidationError):
        replay_events(events, allow_gaps=1)  # type: ignore[arg-type]

    # Non-event in events sequence rejected
    with pytest.raises(AgentTelemetryValidationError):
        replay_events([_build_event(1), "non_event"])  # type: ignore[list-item]

    # Non-sequence rejected
    with pytest.raises(AgentTelemetryValidationError):
        replay_events(12345)  # type: ignore[arg-type]


def test_agent_job_event_replayer_helper() -> None:
    """AgentJobEventReplayer buffers events and supports replay_after and replay_from."""
    events = [_build_event(1), _build_event(2), _build_event(3)]
    replayer = AgentJobEventReplayer.from_events(events, expected_job_id=_VALID_JOB_ID)
    assert replayer.job_id == _VALID_JOB_ID

    after_1 = replayer.replay_after(1)
    assert [e.sequence for e in after_1] == [2, 3]

    from_2 = replayer.replay_from(2)
    assert [e.sequence for e in from_2] == [2, 3]

    # Empty events require expected_job_id
    empty_replayer = AgentJobEventReplayer.from_events([], expected_job_id=_VALID_JOB_ID)
    assert empty_replayer.events == ()

    with pytest.raises(AgentTelemetryValidationError):
        AgentJobEventReplayer.from_events([])
