"""Deterministic unit tests for the cooperative completion deadline boundary.

Verifies:
- Public API exports, exception classes, and constant error messages.
- Module and function docstrings document cooperative cancellation, adapter waits/retries,
  no attempt count, no hard preemption, and no billing guarantee.
- Return of successful ChatCompletionResult by identity and exactly one invocation.
- Strict input validation before callback invocation (callable check, exact int/float
  types, bool rejection, huge int safety, NaN/inf rejection, range bounds).
- Redaction of synchronous callable throw and async failures, even with sensitive foreign types.
- Provider-side TimeoutError before local deadline mapped to unavailable, not local expiry.
- Local deadline expiration with cooperative provider cleanup.
- Rejection of late returns from callbacks that swallow CancelledError.
- Handling of unrelated exceptions raised after catching local cancellation.
- External task cancellation propagation without child task leftovers.
- Strict rejection of non-exact ChatCompletionResult objects without property introspection.
- Synchronization events and bounded waits with no loose wall-clock assertions or model spend.
"""

from __future__ import annotations

import asyncio
import math
from typing import Final

import pytest

import saraswati_api.ai.completion_deadline as deadline_mod
from saraswati_api.ai.completion_deadline import (
    COMPLETION_DEADLINE_EXCEEDED_ERROR_MESSAGE,
    COMPLETION_DEADLINE_FAILURE_ERROR_MESSAGE,
    COMPLETION_DEADLINE_VALIDATION_ERROR_MESSAGE,
    CompletionDeadlineExceededError,
    CompletionDeadlineFailure,
    CompletionDeadlineValidationError,
    complete_before_deadline,
)
from saraswati_api.ai.models import ChatCompletionResult, Usage


class DummyInt(int):
    """Subclass of int to verify exact type checks without coercion."""

    def __ge__(self, other: object) -> bool:
        raise AssertionError("Comparison operator __ge__ called on DummyInt")

    def __gt__(self, other: object) -> bool:
        raise AssertionError("Comparison operator __gt__ called on DummyInt")

    def __le__(self, other: object) -> bool:
        raise AssertionError("Comparison operator __le__ called on DummyInt")

    def __lt__(self, other: object) -> bool:
        raise AssertionError("Comparison operator __lt__ called on DummyInt")


class DummyFloat(float):
    """Subclass of float to verify exact type checks without coercion."""

    def __ge__(self, other: object) -> bool:
        raise AssertionError("Comparison operator __ge__ called on DummyFloat")

    def __gt__(self, other: object) -> bool:
        raise AssertionError("Comparison operator __gt__ called on DummyFloat")

    def __le__(self, other: object) -> bool:
        raise AssertionError("Comparison operator __le__ called on DummyFloat")

    def __lt__(self, other: object) -> bool:
        raise AssertionError("Comparison operator __lt__ called on DummyFloat")


class DummyResultSubclass(ChatCompletionResult):
    """Subclass of ChatCompletionResult to verify exact type checks."""


class CanaryResultSubclass(ChatCompletionResult):
    """Subclass of ChatCompletionResult that raises if any attribute is accessed."""

    def __getattribute__(self, name: str) -> object:
        if name == "__class__":
            return super().__getattribute__(name)
        raise AssertionError(f"CANARY_RESULT_PROPERTY_ACCESSED: {name}")


class SensitiveForeignError(Exception):
    """Custom exception with sensitive payload fields."""

    def __init__(self, secret: str) -> None:
        super().__init__(secret)
        self.secret = secret


class CanaryForeignError(Exception):
    """Foreign exception with canary property that raises on attribute access."""

    @property
    def __class__(self) -> type:
        raise AssertionError("CANARY_EXCEPTION_CLASS_ACCESSED")


# =============================================================================
# 1. Public API Exports, Exception Hierarchy, and Constant Messages
# =============================================================================


def test_public_exports_and_shape() -> None:
    assert issubclass(CompletionDeadlineValidationError, ValueError)
    assert issubclass(CompletionDeadlineExceededError, TimeoutError)
    assert issubclass(CompletionDeadlineFailure, RuntimeError)

    assert (
        COMPLETION_DEADLINE_VALIDATION_ERROR_MESSAGE
        == "Invalid agent completion deadline"
    )
    assert (
        COMPLETION_DEADLINE_EXCEEDED_ERROR_MESSAGE
        == "Agent completion deadline exceeded"
    )
    assert (
        COMPLETION_DEADLINE_FAILURE_ERROR_MESSAGE
        == "Agent completion unavailable"
    )


def test_exception_constructors_ignore_caller_text() -> None:
    val_err = CompletionDeadlineValidationError(
        "SENSITIVE_LEAK_PARAM", secret_kwarg="LEAK"
    )
    assert str(val_err) == COMPLETION_DEADLINE_VALIDATION_ERROR_MESSAGE
    assert val_err.args == (COMPLETION_DEADLINE_VALIDATION_ERROR_MESSAGE,)
    assert (
        repr(val_err)
        == f"CompletionDeadlineValidationError({COMPLETION_DEADLINE_VALIDATION_ERROR_MESSAGE!r})"
    )
    assert not hasattr(val_err, "secret_kwarg")

    exc_err = CompletionDeadlineExceededError(
        "SENSITIVE_LEAK_PARAM", secret_kwarg="LEAK"
    )
    assert str(exc_err) == COMPLETION_DEADLINE_EXCEEDED_ERROR_MESSAGE
    assert exc_err.args == (COMPLETION_DEADLINE_EXCEEDED_ERROR_MESSAGE,)
    assert (
        repr(exc_err)
        == f"CompletionDeadlineExceededError({COMPLETION_DEADLINE_EXCEEDED_ERROR_MESSAGE!r})"
    )
    assert not hasattr(exc_err, "secret_kwarg")

    fail_err = CompletionDeadlineFailure(
        "SENSITIVE_LEAK_PARAM", secret_kwarg="LEAK"
    )
    assert str(fail_err) == COMPLETION_DEADLINE_FAILURE_ERROR_MESSAGE
    assert fail_err.args == (COMPLETION_DEADLINE_FAILURE_ERROR_MESSAGE,)
    assert (
        repr(fail_err)
        == f"CompletionDeadlineFailure({COMPLETION_DEADLINE_FAILURE_ERROR_MESSAGE!r})"
    )
    assert not hasattr(fail_err, "secret_kwarg")


def test_docstring_requirements() -> None:
    for doc in (deadline_mod.__doc__, complete_before_deadline.__doc__):
        assert doc is not None
        lower_doc = doc.lower()
        assert "cooperative cancellation" in lower_doc
        assert "adapter internal waits/retries" in lower_doc
        assert "no attempt count" in lower_doc
        assert "not hard preemption" in lower_doc
        assert "blocking/noncooperative code" in lower_doc
        assert "not a billing guarantee" in lower_doc


# =============================================================================
# 2. Success Identity and Exactly One Invocation
# =============================================================================


@pytest.mark.anyio
async def test_success_returns_exact_identity_and_invokes_once() -> None:
    expected_result = ChatCompletionResult(
        content="Success content",
        role="assistant",
        finish_reason="stop",
        usage=Usage(prompt_tokens=10, completion_tokens=20, total_tokens=30),
        model="gpt-test",
    )
    call_count = 0

    async def fake_adapter() -> ChatCompletionResult:
        nonlocal call_count
        call_count += 1
        await asyncio.sleep(0.001)
        return expected_result

    result = await complete_before_deadline(fake_adapter, timeout_seconds=5.0)
    assert call_count == 1
    assert result is expected_result


@pytest.mark.anyio
async def test_success_with_valid_boundary_values() -> None:
    expected = ChatCompletionResult(content="ok")

    # Lower bound float
    async def adapter_low() -> ChatCompletionResult:
        return expected

    res1 = await complete_before_deadline(adapter_low, timeout_seconds=0.01)
    assert res1 is expected

    # Upper bound float
    res2 = await complete_before_deadline(adapter_low, timeout_seconds=300.0)
    assert res2 is expected

    # Integer timeouts
    res3 = await complete_before_deadline(adapter_low, timeout_seconds=1)
    assert res3 is expected

    res4 = await complete_before_deadline(adapter_low, timeout_seconds=300)
    assert res4 is expected


# =============================================================================
# 3. Input Validation Before Callback Invocation
# =============================================================================


@pytest.mark.anyio
@pytest.mark.parametrize(
    "invalid_complete",
    [
        None,
        "not_callable",
        123,
        ["callable"],
        {"complete": True},
        object(),
    ],
)
async def test_invalid_callable_rejected_before_invocation(
    invalid_complete: object,
) -> None:
    with pytest.raises(CompletionDeadlineValidationError) as exc_info:
        await complete_before_deadline(
            invalid_complete,  # type: ignore[arg-type]
            timeout_seconds=5.0,
        )
    assert exc_info.value.args == (COMPLETION_DEADLINE_VALIDATION_ERROR_MESSAGE,)


@pytest.mark.anyio
@pytest.mark.parametrize(
    "invalid_timeout",
    [
        # Bools
        True,
        False,
        # None and strings
        None,
        "5.0",
        "10",
        b"5.0",
        # Subclasses of int and float
        DummyInt(5),
        DummyFloat(5.0),
        # Containers
        [5.0],
        (5.0,),
        # Non-finite floats
        float("nan"),
        float("inf"),
        float("-inf"),
        # Bounds violations: lower
        0,
        0.0,
        -0.0,
        -1,
        -0.01,
        -5.0,
        0.0099999,
        # Bounds violations: upper
        300.0001,
        301,
        1000,
        10000.0,
    ],
)
async def test_invalid_timeout_rejected_before_callback_invocation(
    invalid_timeout: object,
) -> None:
    invoked = False

    async def fake_adapter() -> ChatCompletionResult:
        nonlocal invoked
        invoked = True
        return ChatCompletionResult(content="unexpected")

    with pytest.raises(CompletionDeadlineValidationError) as exc_info:
        await complete_before_deadline(
            fake_adapter,
            timeout_seconds=invalid_timeout,  # type: ignore[arg-type]
        )
    assert exc_info.value.args == (COMPLETION_DEADLINE_VALIDATION_ERROR_MESSAGE,)
    assert not invoked, "Callback was invoked despite invalid timeout_seconds"


@pytest.mark.anyio
async def test_huge_ints_rejected_safely_before_callback() -> None:
    invoked = False

    async def fake_adapter() -> ChatCompletionResult:
        nonlocal invoked
        invoked = True
        return ChatCompletionResult(content="unexpected")

    for huge_val in (10**10000, -(10**10000), 10**100, 65536):
        with pytest.raises(CompletionDeadlineValidationError) as exc_info:
            await complete_before_deadline(fake_adapter, timeout_seconds=huge_val)
        assert exc_info.value.args == (COMPLETION_DEADLINE_VALIDATION_ERROR_MESSAGE,)
        assert not invoked, "Callback was invoked on huge int timeout"


# =============================================================================
# 4. Synchronous Callable Throw and Async Failure Redaction
# =============================================================================


@pytest.mark.anyio
async def test_synchronous_callable_throw_redacted_to_unavailable() -> None:
    def sync_exploding_callback() -> asyncio.Future[ChatCompletionResult]:
        raise ValueError("PRIVATE_SYNC_CREDENTIAL_KEY_98765")

    with pytest.raises(CompletionDeadlineFailure) as exc_info:
        await complete_before_deadline(
            sync_exploding_callback,  # type: ignore[arg-type]
            timeout_seconds=5.0,
        )
    assert exc_info.value.args == (COMPLETION_DEADLINE_FAILURE_ERROR_MESSAGE,)
    assert exc_info.value.__cause__ is None
    assert exc_info.value.__suppress_context__
    assert "PRIVATE_SYNC_CREDENTIAL_KEY_98765" not in str(exc_info.value)
    assert "PRIVATE_SYNC_CREDENTIAL_KEY_98765" not in repr(exc_info.value)


@pytest.mark.anyio
async def test_async_failure_redacted_to_unavailable() -> None:
    async def async_exploding_callback() -> ChatCompletionResult:
        await asyncio.sleep(0.001)
        raise RuntimeError("PRIVATE_ASYNC_DATABASE_DSN_SECRET")

    with pytest.raises(CompletionDeadlineFailure) as exc_info:
        await complete_before_deadline(
            async_exploding_callback,
            timeout_seconds=5.0,
        )
    assert exc_info.value.args == (COMPLETION_DEADLINE_FAILURE_ERROR_MESSAGE,)
    assert exc_info.value.__cause__ is None
    assert exc_info.value.__suppress_context__
    assert "PRIVATE_ASYNC_DATABASE_DSN_SECRET" not in str(exc_info.value)
    assert "PRIVATE_ASYNC_DATABASE_DSN_SECRET" not in repr(exc_info.value)


@pytest.mark.anyio
async def test_foreign_exception_with_sensitive_fields_redacted() -> None:
    async def sensitive_callback() -> ChatCompletionResult:
        raise SensitiveForeignError("CARRIER_SECRET_TOKEN_4321")

    with pytest.raises(CompletionDeadlineFailure) as exc_info:
        await complete_before_deadline(
            sensitive_callback,
            timeout_seconds=5.0,
        )
    assert exc_info.value.args == (COMPLETION_DEADLINE_FAILURE_ERROR_MESSAGE,)
    assert exc_info.value.__cause__ is None
    assert not hasattr(exc_info.value, "secret")
    assert "CARRIER_SECRET_TOKEN_4321" not in str(exc_info.value)


@pytest.mark.anyio
async def test_foreign_exception_metadata_is_not_accessed() -> None:
    async def canary_callback() -> ChatCompletionResult:
        raise CanaryForeignError()

    with pytest.raises(CompletionDeadlineFailure) as exc_info:
        await complete_before_deadline(
            canary_callback,
            timeout_seconds=5.0,
        )
    assert exc_info.value.args == (COMPLETION_DEADLINE_FAILURE_ERROR_MESSAGE,)
    assert exc_info.value.__cause__ is None


@pytest.mark.anyio
async def test_non_awaitable_return_fails_unavailable() -> None:
    def sync_non_awaitable() -> ChatCompletionResult:
        return ChatCompletionResult(content="non-coroutine")  # type: ignore[return-value]

    with pytest.raises(CompletionDeadlineFailure) as exc_info:
        await complete_before_deadline(
            sync_non_awaitable,  # type: ignore[arg-type]
            timeout_seconds=5.0,
        )
    assert exc_info.value.args == (COMPLETION_DEADLINE_FAILURE_ERROR_MESSAGE,)
    assert exc_info.value.__cause__ is None


# =============================================================================
# 5. Provider TimeoutError Before Local Deadline
# =============================================================================


@pytest.mark.anyio
async def test_provider_timeout_error_before_deadline_is_unavailable() -> None:
    """A provider TimeoutError before this boundary's deadline is unavailable, not a local expiry."""
    async def provider_timeout_callback() -> ChatCompletionResult:
        await asyncio.sleep(0.001)
        raise TimeoutError("upstream socket read timeout")

    with pytest.raises(CompletionDeadlineFailure) as exc_info:
        await complete_before_deadline(
            provider_timeout_callback,
            timeout_seconds=5.0,
        )
    assert exc_info.value.args == (COMPLETION_DEADLINE_FAILURE_ERROR_MESSAGE,)
    assert exc_info.value.__cause__ is None
    assert exc_info.value.__suppress_context__
    assert type(exc_info.value) is CompletionDeadlineFailure


# =============================================================================
# 6. Local Timeout Expiration and Cooperative Cleanup
# =============================================================================


@pytest.mark.anyio
async def test_local_timeout_expires_and_runs_cleanup() -> None:
    started_event = asyncio.Event()
    hang_event = asyncio.Event()
    finally_event = asyncio.Event()

    async def hanging_adapter() -> ChatCompletionResult:
        started_event.set()
        try:
            await hang_event.wait()
            return ChatCompletionResult(content="never reached")
        finally:
            finally_event.set()

    with pytest.raises(CompletionDeadlineExceededError) as exc_info:
        await complete_before_deadline(hanging_adapter, timeout_seconds=0.02)

    assert exc_info.value.args == (COMPLETION_DEADLINE_EXCEEDED_ERROR_MESSAGE,)
    assert exc_info.value.__cause__ is None
    assert started_event.is_set()
    assert finally_event.is_set()


@pytest.mark.anyio
async def test_cooperative_callback_swallowing_cancellation_is_rejected_as_exceeded() -> None:
    """A callback catching CancelledError and returning late must still be rejected as exceeded."""
    started_event = asyncio.Event()

    async def swallow_cancel_adapter() -> ChatCompletionResult:
        started_event.set()
        try:
            await asyncio.sleep(10.0)
        except asyncio.CancelledError:
            # Swallows cancellation and returns a result late
            return ChatCompletionResult(content="late return")
        return ChatCompletionResult(content="unreachable")

    with pytest.raises(CompletionDeadlineExceededError) as exc_info:
        await complete_before_deadline(swallow_cancel_adapter, timeout_seconds=0.02)

    assert type(exc_info.value) is CompletionDeadlineExceededError
    assert exc_info.value.args == (COMPLETION_DEADLINE_EXCEEDED_ERROR_MESSAGE,)
    assert exc_info.value.__cause__ is None


@pytest.mark.anyio
async def test_cooperative_callback_raising_unrelated_error_after_cancellation_is_exceeded() -> None:
    """A callback catching CancelledError and raising an error must be mapped to exceeded."""
    started_event = asyncio.Event()

    async def raise_after_cancel_adapter() -> ChatCompletionResult:
        started_event.set()
        try:
            await asyncio.sleep(10.0)
        except asyncio.CancelledError:
            raise RuntimeError("cleanup error during cancellation")
        return ChatCompletionResult(content="unreachable")

    with pytest.raises(CompletionDeadlineExceededError) as exc_info:
        await complete_before_deadline(raise_after_cancel_adapter, timeout_seconds=0.02)

    assert type(exc_info.value) is CompletionDeadlineExceededError
    assert exc_info.value.args == (COMPLETION_DEADLINE_EXCEEDED_ERROR_MESSAGE,)
    assert exc_info.value.__cause__ is None


@pytest.mark.anyio
@pytest.mark.parametrize("raises", [False, True])
async def test_elapsed_deadline_before_timer_runs_rejects_result_or_error(
    monkeypatch: pytest.MonkeyPatch,
    raises: bool,
) -> None:
    loop = asyncio.get_running_loop()
    now = loop.time()
    with monkeypatch.context() as clock_patch:
        clock_patch.setattr(loop, "time", lambda: now)

        async def adapter() -> ChatCompletionResult:
            nonlocal now
            # Advance the clock without giving the event loop a chance to fire the timeout.
            now += 1.0
            if raises:
                raise RuntimeError("PRIVATE_LATE_ERROR")
            return ChatCompletionResult(content="late")

        with pytest.raises(CompletionDeadlineExceededError, match="^Agent completion deadline exceeded$"):
            await complete_before_deadline(adapter, timeout_seconds=1.0)


# =============================================================================
# 7. External Cancellation Propagation
# =============================================================================


@pytest.mark.anyio
async def test_external_cancellation_propagates_without_child_tasks() -> None:
    """External task cancellation propagates asyncio.CancelledError untouched."""
    started = asyncio.Event()
    exited = asyncio.Event()
    adapter_task: asyncio.Task | None = None
    baseline_tasks = asyncio.all_tasks()

    async def cooperative_adapter() -> ChatCompletionResult:
        nonlocal adapter_task
        adapter_task = asyncio.current_task()
        started.set()
        try:
            await asyncio.Event().wait()
        finally:
            exited.set()
        return ChatCompletionResult(content="done")

    task = asyncio.create_task(
        complete_before_deadline(cooperative_adapter, timeout_seconds=30.0)
    )
    try:
        await asyncio.wait_for(started.wait(), timeout=5.0)
        task.cancel("caller cancellation")
        with pytest.raises(asyncio.CancelledError) as caught:
            await asyncio.wait_for(task, timeout=5.0)
        assert caught.value.args == ("caller cancellation",)
        assert adapter_task is task
        assert exited.is_set()
        assert not (asyncio.all_tasks() - baseline_tasks)
    finally:
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)


# =============================================================================
# 8. Rejection of Non-Exact ChatCompletionResult Without Introspection
# =============================================================================


@pytest.mark.anyio
@pytest.mark.parametrize(
    "invalid_result",
    [
        None,
        "raw string response",
        {"content": "dict response"},
        42,
        DummyResultSubclass(content="subclass"),
    ],
)
async def test_non_exact_result_rejected_as_unavailable(invalid_result: object) -> None:
    async def adapter_invalid_result() -> ChatCompletionResult:
        return invalid_result  # type: ignore[return-value]

    with pytest.raises(CompletionDeadlineFailure) as exc_info:
        await complete_before_deadline(adapter_invalid_result, timeout_seconds=5.0)

    assert exc_info.value.args == (COMPLETION_DEADLINE_FAILURE_ERROR_MESSAGE,)
    assert exc_info.value.__cause__ is None


@pytest.mark.anyio
async def test_result_subclass_canary_is_not_introspected() -> None:
    """Non-exact ChatCompletionResult is rejected without accessing properties."""
    canary = object.__new__(CanaryResultSubclass)

    async def adapter_canary() -> ChatCompletionResult:
        return canary

    with pytest.raises(CompletionDeadlineFailure) as exc_info:
        await complete_before_deadline(adapter_canary, timeout_seconds=5.0)

    assert exc_info.value.args == (COMPLETION_DEADLINE_FAILURE_ERROR_MESSAGE,)
    assert exc_info.value.__cause__ is None
