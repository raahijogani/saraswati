"""Bounded learning turn composition helper for Saraswati learning agents.

This module composes turn budget reservation and completion deadline enforcement
for a single learning-agent chat completion turn.

Cooperative cancellation:
Relies on cooperative cancellation from the callback. This boundary does not provide
hard preemption for blocking or non-cooperative code and cannot forcibly interrupt
synchronous or non-cooperative CPU-bound execution.

Adapter waits and retries:
The timeout boundary includes adapter internal waits and retries if any, but maintains
no attempt count. All elapsed time within the callback counts against the single deadline.

Job budget and billing:
Reservations bound logical model calls and requested maximum output tokens for a
sequential job. This helper is not a billing guarantee, does not count prompt tokens,
actual token usage, or provider retry attempts, and does not replace job-level budget
accounting. The trusted, adapter-bound callback receives only the validated requested
max_tokens limit; caller binds messages and parameters.

Concurrency, budget reuse, and external cancellation:
Sequential single-job execution only. Concurrent budget sharing or reusing the original
unreserved budget across multiple calls is explicitly unsupported. External cancellation
and BaseException propagate directly without returning an outcome; the contract
explicitly requires the caller to terminate the job after external cancellation and
never resume from the original budget.

Persistence:
No job persistence. All budget and outcome state is held in-memory by the caller.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Final, Literal

from .completion_deadline import (
    CompletionDeadlineExceededError,
    CompletionDeadlineFailure,
    CompletionDeadlineValidationError,
    complete_before_deadline,
)
from .models import ChatCompletionResult
from .turn_budget import TurnBudget, reserve_turn

__all__ = [
    "AgentTurnOutcome",
    "AgentTurnStatus",
    "run_agent_turn",
]

AgentTurnStatus = Literal["completed", "deadline_exceeded", "unavailable"]

_VALID_STATUSES: Final[frozenset[str]] = frozenset(
    {"completed", "deadline_exceeded", "unavailable"}
)


@dataclass(frozen=True, slots=True)
class AgentTurnOutcome:
    """Immutable outcome of a single bounded learning turn.

    Attributes:
        budget: The TurnBudget state reflecting this turn's reservation.
        status: Status literal ('completed', 'deadline_exceeded', or 'unavailable').
        result: Exact ChatCompletionResult on success, or None on failure/deadline exceeded.
    """

    budget: TurnBudget
    status: AgentTurnStatus
    result: ChatCompletionResult | None = None

    def __post_init__(self) -> None:
        if type(self.budget) is not TurnBudget:
            raise TypeError("AgentTurnOutcome.budget must be an exact TurnBudget instance")
        if type(self.status) is not str or self.status not in _VALID_STATUSES:
            raise ValueError("Invalid AgentTurnOutcome.status")
        if self.status == "completed":
            if type(self.result) is not ChatCompletionResult:
                raise ValueError(
                    "AgentTurnOutcome with status='completed' requires exact ChatCompletionResult"
                )
        elif self.result is not None:
            raise ValueError("Non-completed AgentTurnOutcome requires result=None")

    @classmethod
    def completed(
        cls, budget: TurnBudget, result: ChatCompletionResult
    ) -> AgentTurnOutcome:
        """Create a completed outcome with exact ChatCompletionResult."""
        return cls(budget=budget, status="completed", result=result)

    @classmethod
    def deadline_exceeded(cls, budget: TurnBudget) -> AgentTurnOutcome:
        """Create a deadline_exceeded outcome with result=None."""
        return cls(budget=budget, status="deadline_exceeded", result=None)

    @classmethod
    def unavailable(cls, budget: TurnBudget) -> AgentTurnOutcome:
        """Create an unavailable outcome with result=None."""
        return cls(budget=budget, status="unavailable", result=None)


async def run_agent_turn(
    budget: TurnBudget,
    complete: Callable[[int], Awaitable[ChatCompletionResult]],
    *,
    max_tokens: int,
    timeout_seconds: float,
) -> AgentTurnOutcome:
    """Execute one bounded learning turn with budget reservation and deadline enforcement.

    Validates the completion callback before any reservations. Reserves one turn and
    max_tokens requested output tokens against the provided budget. Awaits the callback
    inline within complete_before_deadline passing only the exact validated max_tokens.

    Cooperative cancellation:
    Relies on cooperative cancellation from the callback; no hard preemption.

    Job budget and billing:
    Does not provide provider billing guarantees or actual token usage tracking.
    Every returned outcome carries the already-reserved budget including on failure
    or timeout; reservations are not refunded.

    Concurrency and cancellation:
    Sequential single-job execution only. Reusing the original budget or concurrent
    calls is explicitly unsupported. External cancellation and BaseException propagate
    directly without returning an outcome; caller contract explicitly requires terminating
    the job after external cancellation rather than resuming from the original budget.

    Parameters:
        budget: Current TurnBudget state.
        complete: Trusted adapter callback accepting requested max_tokens positional arg.
        max_tokens: Requested maximum output tokens to reserve and pass to callback.
        timeout_seconds: Timeout in seconds for the completion attempt.

    Returns:
        AgentTurnOutcome with status 'completed' and exact result on success,
        'deadline_exceeded' and None if deadline expires, or
        'unavailable' and None if completion fails or is unavailable.

    Raises:
        CompletionDeadlineValidationError: If complete is not callable or timeout_seconds
            is invalid.
        TurnBudgetValidationError: If budget or max_tokens configuration is invalid.
        TurnBudgetExhaustedError: If budget limits would be exceeded.
        asyncio.CancelledError: If the enclosing task is externally cancelled.
    """
    if not callable(complete):
        raise CompletionDeadlineValidationError()

    reserved_budget = reserve_turn(budget, max_tokens=max_tokens)

    try:
        result = await complete_before_deadline(
            lambda: complete(max_tokens),
            timeout_seconds=timeout_seconds,
        )
    except CompletionDeadlineExceededError:
        return AgentTurnOutcome.deadline_exceeded(reserved_budget)
    except CompletionDeadlineFailure:
        return AgentTurnOutcome.unavailable(reserved_budget)

    return AgentTurnOutcome.completed(reserved_budget, result)
