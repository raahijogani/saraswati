"""Thin composition of static educational role messages with bounded single-turn execution.

This module composes Saraswati educational role message generation with single-turn
budget reservation and deadline enforcement. It binds static, trusted role instructions
and structured learner payloads with an adapter-bound completion callback and executes
one bounded learning turn.

Cooperative cancellation and hard preemption:
Relies on cooperative cancellation from the completion adapter. This boundary does not
provide hard preemption for blocking or non-cooperative code and cannot forcibly
interrupt synchronous or non-cooperative CPU-bound execution.

Adapter waits and retries:
The timeout boundary includes adapter internal waits and retries if any, but maintains
no attempt count. All elapsed time within the callback counts against the single deadline.

Job budget and billing:
Reservations bound logical model calls and requested maximum output tokens for a
sequential job. This helper makes no token usage, billing, or provider retry claims,
does not count prompt tokens or actual token usage, and does not replace job-level
budget accounting.

Concurrency, budget reuse, and external cancellation:
Sequential single-job execution only. Concurrent budget sharing or reusing an unreserved
budget across multiple calls is explicitly unsupported. The caller supplies the trusted
bound completion method, owns its lifecycle, must carry the returned budget sequentially
after success, failure, or deadline exceeded, and must terminate execution on external
cancellation or BaseException rather than resuming from a prior budget.

Architectural and safety boundaries:
1. Public Protocol:
   LearningCompletion specifies the callable interface accepting two ChatMessages
   (system prompt and user payload) and keyword-only max_tokens, compatible with
   ChatCompletionClient.complete bound method and test fakes.
2. Callback validation first:
   Validates callable(complete) first using CompletionDeadlineValidationError before
   constructing messages.
3. Pure message delegation:
   Delegates message construction and input validation to build_learning_role_messages.
   System prompts remain static and untrusted context is isolated.
4. Delegation to single-turn execution:
   Passes an inline closure to run_agent_turn, avoiding duplicate validation or
   reservation. No adapter calls during preparation, no catches or new errors,
   no temperature override, no output parsing or transformation, no spawned tasks,
   and no retries.
"""

from __future__ import annotations

from collections.abc import Awaitable
from typing import Protocol

from .completion_deadline import CompletionDeadlineValidationError
from .learning_roles import LearningRole, build_learning_role_messages
from .models import ChatCompletionResult, ChatMessage
from .single_turn import AgentTurnOutcome, run_agent_turn
from .turn_budget import TurnBudget

__all__ = [
    "LearningCompletion",
    "run_learning_turn",
]


class LearningCompletion(Protocol):
    """Protocol for trusted educational chat completion callables.

    Accepts the bound complete method of ChatCompletionClient or test fakes.
    """

    def __call__(
        self,
        messages: tuple[ChatMessage, ChatMessage],
        /,
        *,
        max_tokens: int,
    ) -> Awaitable[ChatCompletionResult]:
        """Execute a chat completion request for an educational turn.

        Parameters:
            messages: Immutable tuple of (system_message, user_message).
            max_tokens: Maximum requested output tokens reserved for this turn.

        Returns:
            An awaitable resolving to the ChatCompletionResult.
        """
        ...


async def run_learning_turn(
    role: LearningRole,
    budget: TurnBudget,
    complete: LearningCompletion,
    *,
    learner_request: str,
    context: str = "",
    max_tokens: int,
    timeout_seconds: float,
) -> AgentTurnOutcome:
    """Execute a single bounded educational learning turn.

    Validates that complete is callable first using CompletionDeadlineValidationError,
    then builds immutable role messages via build_learning_role_messages. Creates an
    inline closure accepting reserved max_tokens and invoking complete(messages, max_tokens=reserved_max_tokens),
    then awaits and returns run_agent_turn.

    Does not invoke the adapter during preparation, add catches or new errors,
    duplicate validation or reservation, infer roles, supply temperature, parse or
    transform output, spawn tasks, or retry.

    Parameters:
        role: Exact LearningRole enum instance for system prompt selection.
        budget: Current TurnBudget state to reserve against.
        complete: Trusted LearningCompletion callable (e.g. ChatCompletionClient.complete).
        learner_request: Non-empty learner request string (1..4096 code points).
        context: Optional reference context string (0..32768 code points, default empty).
        max_tokens: Requested maximum output tokens to reserve.
        timeout_seconds: Timeout in seconds for the completion attempt.

    Returns:
        AgentTurnOutcome with status 'completed', 'deadline_exceeded', or 'unavailable'.

    Raises:
        CompletionDeadlineValidationError: If complete is not callable or timeout_seconds is invalid.
        LearningRoleInputError: If role, learner_request, or context is invalid.
        TurnBudgetValidationError: If budget or max_tokens configuration is invalid.
        TurnBudgetExhaustedError: If budget limits would be exceeded.
        asyncio.CancelledError: If the enclosing task is externally cancelled.
    """
    if not callable(complete):
        raise CompletionDeadlineValidationError()

    messages = build_learning_role_messages(
        role,
        learner_request=learner_request,
        context=context,
    )

    def closure(reserved_max_tokens: int) -> Awaitable[ChatCompletionResult]:
        return complete(messages, max_tokens=reserved_max_tokens)

    return await run_agent_turn(
        budget,
        closure,
        max_tokens=max_tokens,
        timeout_seconds=timeout_seconds,
    )
