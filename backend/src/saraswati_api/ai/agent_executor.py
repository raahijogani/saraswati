"""Bounded in-memory runtime agent executor for Saraswati educational agents.

Composes bounded AI primitives (turn budget, completion deadline, learning roles,
and single-turn execution) into a pure in-memory runtime agent executor for
educational subagents: planner, prober, teacher, and assessor.

Architectural and safety boundaries:
1. Pure in-memory runtime execution:
   No persistence, database queries, file writes, network calls, background tasks,
   unbounded loops, or provider secrets.
2. Injected completion callback boundary:
   Accepts a trusted completion callable receiving only validated role messages
   and bounded max_tokens. Tests never invoke a real model provider.
3. Strict role template enforcement:
   Role messages must be generated strictly from static role templates
   (planner, prober, teacher, assessor). No caller-supplied arbitrary system prompts
   or role spoofing are permitted.
4. Exact positive bounds before callback:
   Enforces exact bounds on max_turns, max_requested_output_tokens, per-turn
   max_tokens, cooperative overall deadline, and cancellation before any callback.
5. Sanitized immutable outcomes:
   Returns immutable outcomes for completed, deadline_exceeded, unavailable,
   cancelled, and budget_exhausted cases, exposing safe counters only. Raw provider
   errors, traceback details, or internal prompts are never leaked in outcomes.
6. Clean cancellation:
   Preserves external cancellation semantics (never swallows BaseException);
   marks cancelled budgets and prevents budget reuse after cancellation.
"""

from __future__ import annotations

import asyncio
import math
import weakref
from dataclasses import dataclass
from typing import Final, Literal

from .completion_deadline import (
    CompletionDeadlineExceededError,
    CompletionDeadlineFailure,
    CompletionDeadlineValidationError,
    complete_before_deadline,
)
from .learning_roles import (
    LearningRole,
    LearningRoleInputError,
    build_learning_role_messages,
)
from .learning_turn import LearningCompletion
from .models import ChatCompletionResult
from .turn_budget import (
    TurnBudget,
    TurnBudgetExhaustedError,
    TurnBudgetValidationError,
    reserve_turn,
)

__all__ = [
    "AGENT_EXECUTOR_VALIDATION_ERROR_MESSAGE",
    "AgentExecutionOutcome",
    "AgentExecutionRequest",
    "AgentExecutionStatus",
    "AgentExecutor",
    "AgentExecutorValidationError",
    "AgentOutcome",
    "AgentRequest",
    "execute",
    "execute_agent",
]

AGENT_EXECUTOR_VALIDATION_ERROR_MESSAGE: Final[str] = "Invalid agent executor request"

AgentExecutionStatus = Literal[
    "completed",
    "deadline_exceeded",
    "unavailable",
    "cancelled",
    "budget_exhausted",
]

_VALID_STATUSES: Final[frozenset[str]] = frozenset(
    {"completed", "deadline_exceeded", "unavailable", "cancelled", "budget_exhausted"}
)


class AgentExecutorValidationError(ValueError):
    """Raised when agent executor request or configuration is invalid.

    The constructor accepts and ignores arbitrary arguments so that str, repr,
    and args contain only the constant message 'Invalid agent executor request'.
    """

    _MESSAGE: Final[str] = AGENT_EXECUTOR_VALIDATION_ERROR_MESSAGE

    def __init__(self, *args: object, **kwargs: object) -> None:
        super().__init__(self._MESSAGE)

    def __str__(self) -> str:
        return self._MESSAGE

    def __repr__(self) -> str:
        return f"{self.__class__.__name__}({self._MESSAGE!r})"


def _validate_timeout(timeout_seconds: object) -> float:
    """Validate timeout_seconds to exact builtin int or float in range [0.01, 300.0]."""
    if type(timeout_seconds) not in (int, float):
        raise CompletionDeadlineValidationError()

    if type(timeout_seconds) is int:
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


# Weak identity registry prevents reuse after cancellation without retaining every
# budget for the life of the process. The weakref callback also removes stale IDs,
# so Python object-id reuse cannot inherit cancellation from another budget.
_cancelled_budget_refs: dict[int, weakref.ReferenceType[TurnBudget]] = {}


def _mark_budget_cancelled(budget: TurnBudget) -> None:
    """Record a live TurnBudget as cancelled without extending its lifetime."""
    key = id(budget)

    def remove(reference: weakref.ReferenceType[TurnBudget], *, key: int = key) -> None:
        if _cancelled_budget_refs.get(key) is reference:
            _cancelled_budget_refs.pop(key, None)

    _cancelled_budget_refs[key] = weakref.ref(budget, remove)


def _is_budget_cancelled(budget: TurnBudget) -> bool:
    """Check cancellation by object identity, removing stale references."""
    key = id(budget)
    reference = _cancelled_budget_refs.get(key)
    if reference is None:
        return False
    if reference() is budget:
        return True
    _cancelled_budget_refs.pop(key, None)
    return False


def _reset_cancellation_registry() -> None:
    """Test helper to reset internal cancelled budgets registry."""
    _cancelled_budget_refs.clear()


@dataclass(frozen=True, slots=True)
class AgentExecutionRequest:
    """Immutable request specification for a single educational agent turn.

    Attributes:
        role: Exact LearningRole enum instance (PLANNER, PROBER, TEACHER, ASSESSOR).
        learner_request: Non-empty learner objective string (1..4096 code points).
        max_tokens: Requested maximum output tokens to reserve for this turn (> 0).
        context: Optional untrusted reference context string (0..32768 code points).
        timeout_seconds: Deadline for completion attempt in seconds ([0.01, 300.0]).
        max_turns: Optional job-level maximum turns limit (> 0).
        max_requested_output_tokens: Optional job-level maximum tokens limit (> 0).
        budget: Optional carried-forward TurnBudget from prior turn.
        cancel_event: Optional asyncio.Event signaling cooperative cancellation.
    """

    role: LearningRole
    learner_request: str
    max_tokens: int
    context: str = ""
    timeout_seconds: float = 30.0
    max_turns: int | None = None
    max_requested_output_tokens: int | None = None
    budget: TurnBudget | None = None
    cancel_event: asyncio.Event | None = None

    def __post_init__(self) -> None:
        # 1. Validate role: must be exact LearningRole enum member
        if type(self.role) is not LearningRole or self.role not in LearningRole:
            raise LearningRoleInputError()

        # 2. Validate learner_request & context: delegate to build_learning_role_messages
        # (checks types, length bounds 1..4096 / 0..32768, non-whitespace, NUL/surrogates)
        build_learning_role_messages(
            self.role,
            learner_request=self.learner_request,
            context=self.context,
        )

        # 3. Validate max_tokens: exact positive builtin int
        if (
            type(self.max_tokens) is not int
            or isinstance(self.max_tokens, bool)
            or self.max_tokens <= 0
        ):
            raise TurnBudgetValidationError()

        # 4. Validate timeout_seconds
        _validate_timeout(self.timeout_seconds)

        # 5. Validate cancel_event if provided
        if self.cancel_event is not None and not isinstance(
            self.cancel_event, asyncio.Event
        ):
            raise AgentExecutorValidationError()

        # 6. Validate budget and job limits
        if self.budget is not None:
            if type(self.budget) is not TurnBudget:
                raise TurnBudgetValidationError()
            if self.max_turns is not None and self.max_turns != self.budget.max_turns:
                raise TurnBudgetValidationError()
            if (
                self.max_requested_output_tokens is not None
                and self.max_requested_output_tokens
                != self.budget.max_requested_output_tokens
            ):
                raise TurnBudgetValidationError()

            # Set max_turns and max_requested_output_tokens from budget if omitted
            if self.max_turns is None:
                object.__setattr__(self, "max_turns", self.budget.max_turns)
            if self.max_requested_output_tokens is None:
                object.__setattr__(
                    self,
                    "max_requested_output_tokens",
                    self.budget.max_requested_output_tokens,
                )
        else:
            if (
                type(self.max_turns) is not int
                or isinstance(self.max_turns, bool)
                or self.max_turns <= 0
            ):
                raise TurnBudgetValidationError()
            if (
                type(self.max_requested_output_tokens) is not int
                or isinstance(self.max_requested_output_tokens, bool)
                or self.max_requested_output_tokens <= 0
            ):
                raise TurnBudgetValidationError()


AgentRequest = AgentExecutionRequest


@dataclass(frozen=True, slots=True)
class AgentExecutionOutcome:
    """Immutable outcome of an agent executor turn execution.

    Attributes:
        status: Execution status ('completed', 'deadline_exceeded', 'unavailable',
            'cancelled', or 'budget_exhausted').
        budget: TurnBudget reflecting reservations made.
        result: Exact ChatCompletionResult on 'completed', None otherwise.
    """

    status: AgentExecutionStatus
    budget: TurnBudget
    result: ChatCompletionResult | None = None

    def __post_init__(self) -> None:
        if type(self.budget) is not TurnBudget:
            raise TypeError(
                "AgentExecutionOutcome.budget must be an exact TurnBudget instance"
            )
        if type(self.status) is not str or self.status not in _VALID_STATUSES:
            raise ValueError("Invalid AgentExecutionOutcome.status")
        if self.status == "completed":
            if type(self.result) is not ChatCompletionResult:
                raise ValueError(
                    "AgentExecutionOutcome with status='completed' requires exact ChatCompletionResult"
                )
        elif self.result is not None:
            raise ValueError("Non-completed AgentExecutionOutcome requires result=None")

    @property
    def turns_reserved(self) -> int:
        """Convenience property for turns reserved on the budget."""
        return self.budget.turns_reserved

    @property
    def requested_output_tokens_reserved(self) -> int:
        """Convenience property for requested output tokens reserved on the budget."""
        return self.budget.requested_output_tokens_reserved

    @property
    def remaining_turns(self) -> int:
        """Convenience property for remaining turns on the budget."""
        return self.budget.remaining_turns

    @property
    def remaining_requested_output_tokens(self) -> int:
        """Convenience property for remaining tokens on the budget."""
        return self.budget.remaining_requested_output_tokens

    @classmethod
    def completed(
        cls, budget: TurnBudget, result: ChatCompletionResult
    ) -> AgentExecutionOutcome:
        """Create a completed outcome with exact ChatCompletionResult."""
        return cls(status="completed", budget=budget, result=result)

    @classmethod
    def deadline_exceeded(cls, budget: TurnBudget) -> AgentExecutionOutcome:
        """Create a deadline_exceeded outcome with result=None."""
        return cls(status="deadline_exceeded", budget=budget, result=None)

    @classmethod
    def unavailable(cls, budget: TurnBudget) -> AgentExecutionOutcome:
        """Create an unavailable outcome with result=None."""
        return cls(status="unavailable", budget=budget, result=None)

    @classmethod
    def cancelled(cls, budget: TurnBudget) -> AgentExecutionOutcome:
        """Create a cancelled outcome with result=None."""
        return cls(status="cancelled", budget=budget, result=None)

    @classmethod
    def budget_exhausted(cls, budget: TurnBudget) -> AgentExecutionOutcome:
        """Create a budget_exhausted outcome with result=None."""
        return cls(status="budget_exhausted", budget=budget, result=None)


AgentOutcome = AgentExecutionOutcome


async def execute_agent(
    request: AgentExecutionRequest,
    complete: LearningCompletion,
    *,
    budget: TurnBudget | None = None,
    cancel_event: asyncio.Event | None = None,
) -> AgentExecutionOutcome:
    """Execute one bounded learning agent turn within in-memory runtime constraints.

    Enforces bounds on turn and token limits, per-turn max tokens, completion
    deadline, and cancellation before invoking the completion callback. The
    callback receives only validated role messages and bounded max_tokens.

    Sequential budget lifecycle:
    The caller supplies or carries forward the TurnBudget. If budget limits would
    be exceeded, returns status='budget_exhausted' without invoking the callback.

    Cancellation semantics:
    - If cancellation was signaled before the callback (via cancel_event, task
      cancellation, or prior budget cancellation), returns status='cancelled'
      without invoking the callback and marks the budget as cancelled.
    - If external cancellation occurs during callback execution, marks the budget
      as cancelled and re-raises the cancellation exception (preserving BaseException
      semantics). Subsequent attempts to reuse that budget return status='cancelled'
      with zero additional callbacks.

    Parameters:
        request: Immutable AgentExecutionRequest specifying role, learner objective,
            bounds, and optional budget/cancel_event.
        complete: Trusted completion callable adhering to LearningCompletion protocol.
        budget: Optional TurnBudget override; if provided, must match request bounds.
        cancel_event: Optional asyncio.Event signaling cancellation.

    Returns:
        AgentExecutionOutcome with safe counters and result (or None on non-completion).

    Raises:
        CompletionDeadlineValidationError: If complete is not callable or timeout is invalid.
        LearningRoleInputError: If role, learner_request, or context is invalid.
        TurnBudgetValidationError: If budget configuration or limits are invalid.
        AgentExecutorValidationError: If request structure is invalid.
        asyncio.CancelledError: On external task cancellation.
    """
    # 1. Validate callback first before any operations
    if not callable(complete):
        raise CompletionDeadlineValidationError()

    # 2. Validate request type
    if type(request) is not AgentExecutionRequest:
        raise AgentExecutorValidationError()

    # 3. Resolve active TurnBudget
    current_budget: TurnBudget
    if budget is not None:
        if type(budget) is not TurnBudget:
            raise TurnBudgetValidationError()
        if request.max_turns is not None and budget.max_turns != request.max_turns:
            raise TurnBudgetValidationError()
        if (
            request.max_requested_output_tokens is not None
            and budget.max_requested_output_tokens
            != request.max_requested_output_tokens
        ):
            raise TurnBudgetValidationError()
        if request.budget is not None and budget != request.budget:
            raise TurnBudgetValidationError()
        current_budget = budget
    elif request.budget is not None:
        current_budget = request.budget
    else:
        assert request.max_turns is not None
        assert request.max_requested_output_tokens is not None
        current_budget = TurnBudget(
            max_turns=request.max_turns,
            max_requested_output_tokens=request.max_requested_output_tokens,
        )

    # 4. Check cancellation before callback
    active_cancel_event = cancel_event or request.cancel_event
    if active_cancel_event is not None and not isinstance(
        active_cancel_event, asyncio.Event
    ):
        raise AgentExecutorValidationError()

    if _is_budget_cancelled(current_budget):
        return AgentExecutionOutcome.cancelled(current_budget)

    if active_cancel_event is not None and active_cancel_event.is_set():
        _mark_budget_cancelled(current_budget)
        return AgentExecutionOutcome.cancelled(current_budget)

    current_task = asyncio.current_task()
    if (
        current_task is not None
        and hasattr(current_task, "cancelling")
        and current_task.cancelling() > 0
    ):
        _mark_budget_cancelled(current_budget)
        return AgentExecutionOutcome.cancelled(current_budget)

    # 5. Check budget exhaustion before callback
    if (
        current_budget.turns_reserved + 1 > current_budget.max_turns
        or current_budget.requested_output_tokens_reserved + request.max_tokens
        > current_budget.max_requested_output_tokens
    ):
        return AgentExecutionOutcome.budget_exhausted(current_budget)

    # 6. Build validated role messages strictly from existing role template helpers
    messages = build_learning_role_messages(
        request.role,
        learner_request=request.learner_request,
        context=request.context,
    )

    # 7. Reserve turn on budget
    try:
        reserved_budget = reserve_turn(current_budget, max_tokens=request.max_tokens)
    except TurnBudgetExhaustedError:
        return AgentExecutionOutcome.budget_exhausted(current_budget)

    # 8. Execute callback within cooperative deadline and cancellation boundary
    try:
        result = await complete_before_deadline(
            lambda: complete(messages, max_tokens=request.max_tokens),
            timeout_seconds=request.timeout_seconds,
        )
    except CompletionDeadlineExceededError:
        return AgentExecutionOutcome.deadline_exceeded(reserved_budget)
    except CompletionDeadlineFailure:
        return AgentExecutionOutcome.unavailable(reserved_budget)
    except asyncio.CancelledError:
        _mark_budget_cancelled(current_budget)
        _mark_budget_cancelled(reserved_budget)
        raise

    return AgentExecutionOutcome.completed(reserved_budget, result)


execute = execute_agent


class AgentExecutor:
    """In-memory runtime agent executor namespace for Saraswati subagents."""

    execute = staticmethod(execute_agent)
