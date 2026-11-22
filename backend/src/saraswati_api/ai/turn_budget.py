"""Reserve logical model calls and requested output for a sequential learning job.

The caller must carry forward the returned state before each model call. These
reservations are not concurrency control and do not count input tokens, actual
token usage, billing, or provider-internal retries.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Final

__all__ = [
    "TURN_BUDGET_EXHAUSTED_ERROR_MESSAGE",
    "TURN_BUDGET_VALIDATION_ERROR_MESSAGE",
    "TurnBudget",
    "TurnBudgetExhaustedError",
    "TurnBudgetValidationError",
    "reserve_turn",
]

TURN_BUDGET_VALIDATION_ERROR_MESSAGE: Final[str] = "Invalid agent turn budget"
TURN_BUDGET_EXHAUSTED_ERROR_MESSAGE: Final[str] = "Agent turn budget exhausted"


class TurnBudgetValidationError(ValueError):
    """Raised when turn budget configuration or reservation request is invalid.

    The constructor accepts and ignores arbitrary arguments so that str, repr,
    and args contain only the constant message 'Invalid agent turn budget'.
    """

    def __init__(self, *args: object, **kwargs: object) -> None:
        super().__init__(TURN_BUDGET_VALIDATION_ERROR_MESSAGE)

    def __str__(self) -> str:
        return TURN_BUDGET_VALIDATION_ERROR_MESSAGE

    def __repr__(self) -> str:
        return f"{self.__class__.__name__}({TURN_BUDGET_VALIDATION_ERROR_MESSAGE!r})"


class TurnBudgetExhaustedError(RuntimeError):
    """Raised when reserving a turn would exceed turn or token budget limits.

    The constructor accepts and ignores arbitrary arguments so that str, repr,
    and args contain only the constant message 'Agent turn budget exhausted'.
    """

    def __init__(self, *args: object, **kwargs: object) -> None:
        super().__init__(TURN_BUDGET_EXHAUSTED_ERROR_MESSAGE)

    def __str__(self) -> str:
        return TURN_BUDGET_EXHAUSTED_ERROR_MESSAGE

    def __repr__(self) -> str:
        return f"{self.__class__.__name__}({TURN_BUDGET_EXHAUSTED_ERROR_MESSAGE!r})"


def _validate_budget_state(
    max_turns: int,
    max_requested_output_tokens: int,
    turns_reserved: int,
    requested_output_tokens_reserved: int,
) -> None:
    # Constructor accepts only exact builtin ints (never bool/int subclass, never convert).
    if (
        type(max_turns) is not int
        or type(max_requested_output_tokens) is not int
        or type(turns_reserved) is not int
        or type(requested_output_tokens_reserved) is not int
    ):
        raise TurnBudgetValidationError()

    # max_turns and max_requested_output_tokens positive
    if max_turns <= 0 or max_requested_output_tokens <= 0:
        raise TurnBudgetValidationError()

    # counters nonnegative and <= corresponding limits
    if turns_reserved < 0 or requested_output_tokens_reserved < 0:
        raise TurnBudgetValidationError()
    if turns_reserved > max_turns or requested_output_tokens_reserved > max_requested_output_tokens:
        raise TurnBudgetValidationError()

    # Require requested_output_tokens_reserved >= turns_reserved and both counters zero together
    # (every reservation costs >=1 requested token).
    if (turns_reserved == 0) != (requested_output_tokens_reserved == 0):
        raise TurnBudgetValidationError()
    if requested_output_tokens_reserved < turns_reserved:
        raise TurnBudgetValidationError()


@dataclass(frozen=True, slots=True, weakref_slot=True)
class TurnBudget:
    """Immutable limits and reservations for one sequential job."""

    max_turns: int
    max_requested_output_tokens: int
    turns_reserved: int = 0
    requested_output_tokens_reserved: int = 0

    def __post_init__(self) -> None:
        _validate_budget_state(
            self.max_turns,
            self.max_requested_output_tokens,
            self.turns_reserved,
            self.requested_output_tokens_reserved,
        )

    @property
    def remaining_turns(self) -> int:
        """Computed remaining turns available for reservation."""
        return self.max_turns - self.turns_reserved

    @property
    def remaining_requested_output_tokens(self) -> int:
        """Computed remaining requested output tokens available for reservation."""
        return self.max_requested_output_tokens - self.requested_output_tokens_reserved


def reserve_turn(budget: TurnBudget, *, max_tokens: int) -> TurnBudget:
    """Reserve exactly one turn and max_tokens requested output tokens.

    Requires an exact TurnBudget and positive exact builtin int request for max_tokens.
    Validates inputs before calculating, rejects if either limit would be exceeded,
    and accepts exact remaining capacity. Returns a new validated immutable state with
    exactly one additional turn and max_tokens additional requested output tokens,
    never mutating the input; no refunds/reconciliation/clamping.

    This bounds logical model calls and sum of requested maximum output tokens for
    one sequential job whose caller carries forward the returned state before each call.
    It is not concurrency control; it does not count input/actual usage, billing, or
    provider internal retry attempts. No performance or provider enforcement claim.
    """
    if type(budget) is not TurnBudget:
        raise TurnBudgetValidationError()
    if type(max_tokens) is not int:
        raise TurnBudgetValidationError()
    if max_tokens <= 0:
        raise TurnBudgetValidationError()

    try:
        _validate_budget_state(
            budget.max_turns,
            budget.max_requested_output_tokens,
            budget.turns_reserved,
            budget.requested_output_tokens_reserved,
        )
    except (AttributeError, TurnBudgetValidationError):
        raise TurnBudgetValidationError() from None

    if (
        budget.turns_reserved + 1 > budget.max_turns
        or budget.requested_output_tokens_reserved + max_tokens > budget.max_requested_output_tokens
    ):
        raise TurnBudgetExhaustedError()

    return TurnBudget(
        max_turns=budget.max_turns,
        max_requested_output_tokens=budget.max_requested_output_tokens,
        turns_reserved=budget.turns_reserved + 1,
        requested_output_tokens_reserved=budget.requested_output_tokens_reserved + max_tokens,
    )
