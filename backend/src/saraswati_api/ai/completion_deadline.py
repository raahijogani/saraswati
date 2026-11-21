"""Cooperative timeout boundary for a single Saraswati learning-agent chat completion.

This module provides a pure async boundary helper that wraps a single chat
completion callback with an absolute monotonic deadline using asyncio.timeout_at.

Cooperative cancellation:
Relies on cooperative cancellation from the callback. This boundary is not hard preemption
for blocking/noncooperative code and cannot forcibly interrupt synchronous or
non-cooperative CPU-bound execution.

Adapter waits and retries:
The timeout boundary includes adapter internal waits/retries if any but no attempt count.
All elapsed time within the callback counts against the single deadline.

Job budget and billing:
This helper is not a billing guarantee. It does not reserve or refund turns,
translate usage, or replace the overall job budget. The trusted,
cancellation-cooperative zero-argument callback binds the accepted adapter and its
inputs in a future caller.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
import math
from typing import Final

from .models import ChatCompletionResult

__all__ = [
    "COMPLETION_DEADLINE_EXCEEDED_ERROR_MESSAGE",
    "COMPLETION_DEADLINE_FAILURE_ERROR_MESSAGE",
    "COMPLETION_DEADLINE_VALIDATION_ERROR_MESSAGE",
    "CompletionDeadlineExceededError",
    "CompletionDeadlineFailure",
    "CompletionDeadlineValidationError",
    "complete_before_deadline",
]

COMPLETION_DEADLINE_VALIDATION_ERROR_MESSAGE: Final[str] = (
    "Invalid agent completion deadline"
)
COMPLETION_DEADLINE_EXCEEDED_ERROR_MESSAGE: Final[str] = (
    "Agent completion deadline exceeded"
)
COMPLETION_DEADLINE_FAILURE_ERROR_MESSAGE: Final[str] = (
    "Agent completion unavailable"
)


class CompletionDeadlineValidationError(ValueError):
    """Raised when deadline configuration or callback is invalid.

    The constructor accepts and ignores arbitrary arguments so that str, repr,
    and args contain only the constant message 'Invalid agent completion deadline'.
    """

    _MESSAGE: Final[str] = COMPLETION_DEADLINE_VALIDATION_ERROR_MESSAGE

    def __init__(self, *args: object, **kwargs: object) -> None:
        super().__init__(self._MESSAGE)

    def __str__(self) -> str:
        return self._MESSAGE

    def __repr__(self) -> str:
        return f"{self.__class__.__name__}({self._MESSAGE!r})"


class CompletionDeadlineExceededError(TimeoutError):
    """Raised when the agent completion deadline is exceeded.

    The constructor accepts and ignores arbitrary arguments so that str, repr,
    and args contain only the constant message 'Agent completion deadline exceeded'.
    """

    _MESSAGE: Final[str] = COMPLETION_DEADLINE_EXCEEDED_ERROR_MESSAGE

    def __init__(self, *args: object, **kwargs: object) -> None:
        super().__init__(self._MESSAGE)

    def __str__(self) -> str:
        return self._MESSAGE

    def __repr__(self) -> str:
        return f"{self.__class__.__name__}({self._MESSAGE!r})"


class CompletionDeadlineFailure(RuntimeError):
    """Raised when the agent completion is unavailable or fails.

    The constructor accepts and ignores arbitrary arguments so that str, repr,
    and args contain only the constant message 'Agent completion unavailable'.
    """

    _MESSAGE: Final[str] = COMPLETION_DEADLINE_FAILURE_ERROR_MESSAGE

    def __init__(self, *args: object, **kwargs: object) -> None:
        super().__init__(self._MESSAGE)

    def __str__(self) -> str:
        return self._MESSAGE

    def __repr__(self) -> str:
        return f"{self.__class__.__name__}({self._MESSAGE!r})"


def _validate_timeout_seconds(timeout_seconds: object) -> float:
    # Reject bool, non-numeric types, and subclasses of int/float without coercion
    if type(timeout_seconds) not in (int, float):
        raise CompletionDeadlineValidationError()

    if type(timeout_seconds) is int:
        # Safe check against huge ints before float conversion or arithmetic
        if (
            timeout_seconds.bit_length() > 16
            or timeout_seconds < 1
            or timeout_seconds > 300
        ):
            raise CompletionDeadlineValidationError()
        return float(timeout_seconds)

    if not math.isfinite(timeout_seconds):
        raise CompletionDeadlineValidationError()

    if not (0.01 <= timeout_seconds <= 300.0):
        raise CompletionDeadlineValidationError()

    return timeout_seconds


async def complete_before_deadline(
    complete: Callable[[], Awaitable[ChatCompletionResult]],
    *,
    timeout_seconds: float,
) -> ChatCompletionResult:
    """Execute a single chat completion callback within a cooperative timeout boundary.

    Validates inputs before invoking the callback. Computes an absolute event-loop
    monotonic deadline and awaits the callback exactly once inline within a single
    asyncio.timeout_at context.

    Cooperative cancellation:
    Relies on cooperative cancellation from the callback. This helper is not hard preemption
    for blocking/noncooperative code. The timeout includes adapter internal waits/retries
    if any but no attempt count. This helper is not a billing guarantee, does not reserve
    or refund turns, translate usage, or replace the overall job budget. The trusted,
    cancellation-cooperative zero-argument callback binds the accepted adapter and its
    inputs in a future caller.

    Parameters:
        complete: Trusted, zero-argument async callback returning ChatCompletionResult.
        timeout_seconds: Exact builtin int or float in range [0.01, 300].

    Returns:
        The exact ChatCompletionResult returned by the callback by identity.

    Raises:
        CompletionDeadlineValidationError: If complete is not callable or timeout_seconds
            is invalid (type, non-finite, out of range [0.01, 300]).
        CompletionDeadlineExceededError: If the deadline expires or the loop monotonic
            clock is at/past the deadline (including late return after cancellation).
        CompletionDeadlineFailure: If the callback raises an ordinary Exception before
            the deadline, returns a non-exact ChatCompletionResult, or is unavailable.
    """
    if not callable(complete):
        raise CompletionDeadlineValidationError()

    valid_timeout = _validate_timeout_seconds(timeout_seconds)

    loop = asyncio.get_running_loop()
    deadline = loop.time() + valid_timeout

    timeout_scope: asyncio.Timeout | None = None
    try:
        async with asyncio.timeout_at(deadline) as timeout_scope:
            raw_result = await complete()
    except Exception:
        if (
            timeout_scope is not None and timeout_scope.expired()
        ) or loop.time() >= deadline:
            raise CompletionDeadlineExceededError() from None
        raise CompletionDeadlineFailure() from None

    if (
        timeout_scope is not None and timeout_scope.expired()
    ) or loop.time() >= deadline:
        raise CompletionDeadlineExceededError()

    if type(raw_result) is not ChatCompletionResult:
        raise CompletionDeadlineFailure()

    return raw_result
