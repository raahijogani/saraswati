"""Tests for pure agent turn and requested output token reservation helper."""

from __future__ import annotations

from dataclasses import FrozenInstanceError, is_dataclass

import pytest

from saraswati_api.ai.turn_budget import (
    TURN_BUDGET_EXHAUSTED_ERROR_MESSAGE,
    TURN_BUDGET_VALIDATION_ERROR_MESSAGE,
    TurnBudget,
    TurnBudgetExhaustedError,
    TurnBudgetValidationError,
    reserve_turn,
)


class RaisingInt(int):
    """Subclass of int whose arithmetic and comparison operators raise to prove no coercion."""

    def __add__(self, other: object) -> int:
        raise AssertionError("Coercion/arithmetic operator __add__ called on RaisingInt")

    def __radd__(self, other: object) -> int:
        raise AssertionError("Coercion/arithmetic operator __radd__ called on RaisingInt")

    def __sub__(self, other: object) -> int:
        raise AssertionError("Coercion/arithmetic operator __sub__ called on RaisingInt")

    def __rsub__(self, other: object) -> int:
        raise AssertionError("Coercion/arithmetic operator __rsub__ called on RaisingInt")

    def __ge__(self, other: object) -> bool:
        raise AssertionError("Comparison operator __ge__ called on RaisingInt")

    def __gt__(self, other: object) -> bool:
        raise AssertionError("Comparison operator __gt__ called on RaisingInt")

    def __le__(self, other: object) -> bool:
        raise AssertionError("Comparison operator __le__ called on RaisingInt")

    def __lt__(self, other: object) -> bool:
        raise AssertionError("Comparison operator __lt__ called on RaisingInt")

    def __int__(self) -> int:
        raise AssertionError("Conversion operator __int__ called on RaisingInt")

    def __index__(self) -> int:
        raise AssertionError("Conversion operator __index__ called on RaisingInt")


def test_public_exports_and_shape() -> None:
    assert is_dataclass(TurnBudget)
    assert hasattr(TurnBudget, "__slots__")
    assert not hasattr(TurnBudget(1, 1), "__dict__")

    assert issubclass(TurnBudgetValidationError, ValueError)
    assert issubclass(TurnBudgetExhaustedError, RuntimeError)

    val_err = TurnBudgetValidationError()
    assert str(val_err) == TURN_BUDGET_VALIDATION_ERROR_MESSAGE
    assert val_err.args == (TURN_BUDGET_VALIDATION_ERROR_MESSAGE,)
    assert repr(val_err) == f"TurnBudgetValidationError({TURN_BUDGET_VALIDATION_ERROR_MESSAGE!r})"

    exh_err = TurnBudgetExhaustedError()
    assert str(exh_err) == TURN_BUDGET_EXHAUSTED_ERROR_MESSAGE
    assert exh_err.args == (TURN_BUDGET_EXHAUSTED_ERROR_MESSAGE,)
    assert repr(exh_err) == f"TurnBudgetExhaustedError({TURN_BUDGET_EXHAUSTED_ERROR_MESSAGE!r})"


def test_initial_budget_defaults_and_properties() -> None:
    budget = TurnBudget(max_turns=3, max_requested_output_tokens=500)
    assert budget.max_turns == 3
    assert budget.max_requested_output_tokens == 500
    assert budget.turns_reserved == 0
    assert budget.requested_output_tokens_reserved == 0
    assert budget.remaining_turns == 3
    assert budget.remaining_requested_output_tokens == 500

    explicit = TurnBudget(3, 500, 0, 0)
    assert budget == explicit
    assert hash(budget) == hash(explicit)

    # Standard dataclass repr
    assert (
        repr(budget)
        == "TurnBudget(max_turns=3, max_requested_output_tokens=500, turns_reserved=0, requested_output_tokens_reserved=0)"
    )


def test_successive_turn_reservations_and_remaining() -> None:
    b0 = TurnBudget(max_turns=3, max_requested_output_tokens=100)
    assert b0.remaining_turns == 3
    assert b0.remaining_requested_output_tokens == 100

    b1 = reserve_turn(b0, max_tokens=40)
    assert b1.turns_reserved == 1
    assert b1.requested_output_tokens_reserved == 40
    assert b1.remaining_turns == 2
    assert b1.remaining_requested_output_tokens == 60

    b2 = reserve_turn(b1, max_tokens=35)
    assert b2.turns_reserved == 2
    assert b2.requested_output_tokens_reserved == 75
    assert b2.remaining_turns == 1
    assert b2.remaining_requested_output_tokens == 25

    b3 = reserve_turn(b2, max_tokens=25)
    assert b3.turns_reserved == 3
    assert b3.requested_output_tokens_reserved == 100
    assert b3.remaining_turns == 0
    assert b3.remaining_requested_output_tokens == 0

    with pytest.raises(TurnBudgetExhaustedError) as exc_info:
        reserve_turn(b3, max_tokens=1)
    assert str(exc_info.value) == TURN_BUDGET_EXHAUSTED_ERROR_MESSAGE


def test_exact_boundary_turn_exhaustion() -> None:
    budget = TurnBudget(max_turns=1, max_requested_output_tokens=100)
    reserved = reserve_turn(budget, max_tokens=10)
    assert reserved.turns_reserved == 1
    assert reserved.remaining_turns == 0
    assert reserved.remaining_requested_output_tokens == 90

    with pytest.raises(TurnBudgetExhaustedError) as exc_info:
        reserve_turn(reserved, max_tokens=10)
    assert str(exc_info.value) == TURN_BUDGET_EXHAUSTED_ERROR_MESSAGE


def test_exact_boundary_token_exhaustion() -> None:
    budget = TurnBudget(max_turns=5, max_requested_output_tokens=100)
    reserved = reserve_turn(budget, max_tokens=100)
    assert reserved.turns_reserved == 1
    assert reserved.remaining_turns == 4
    assert reserved.remaining_requested_output_tokens == 0

    with pytest.raises(TurnBudgetExhaustedError) as exc_info:
        reserve_turn(reserved, max_tokens=1)
    assert str(exc_info.value) == TURN_BUDGET_EXHAUSTED_ERROR_MESSAGE


def test_independent_turn_exhaustion_while_tokens_remain() -> None:
    budget = TurnBudget(max_turns=2, max_requested_output_tokens=1000)
    b1 = reserve_turn(budget, max_tokens=10)
    b2 = reserve_turn(b1, max_tokens=10)
    assert b2.remaining_turns == 0
    assert b2.remaining_requested_output_tokens == 980

    with pytest.raises(TurnBudgetExhaustedError) as exc_info:
        reserve_turn(b2, max_tokens=10)
    assert str(exc_info.value) == TURN_BUDGET_EXHAUSTED_ERROR_MESSAGE


def test_independent_token_exhaustion_while_turns_remain() -> None:
    budget = TurnBudget(max_turns=10, max_requested_output_tokens=50)
    b1 = reserve_turn(budget, max_tokens=50)
    assert b1.remaining_turns == 9
    assert b1.remaining_requested_output_tokens == 0

    with pytest.raises(TurnBudgetExhaustedError) as exc_info:
        reserve_turn(b1, max_tokens=1)
    assert str(exc_info.value) == TURN_BUDGET_EXHAUSTED_ERROR_MESSAGE


def test_simultaneous_exact_and_overshoot_exhaustion() -> None:
    budget = TurnBudget(max_turns=1, max_requested_output_tokens=50)

    # Overshoot in a single reservation
    with pytest.raises(TurnBudgetExhaustedError) as exc_info:
        reserve_turn(budget, max_tokens=51)
    assert str(exc_info.value) == TURN_BUDGET_EXHAUSTED_ERROR_MESSAGE

    # Exact boundary match on both counters simultaneously
    b1 = reserve_turn(budget, max_tokens=50)
    assert b1.remaining_turns == 0
    assert b1.remaining_requested_output_tokens == 0

    with pytest.raises(TurnBudgetExhaustedError):
        reserve_turn(b1, max_tokens=1)


def test_immutability_and_nonmutation_on_success_and_failure() -> None:
    budget = TurnBudget(max_turns=3, max_requested_output_tokens=100)

    # Immutability of instance attributes
    with pytest.raises((FrozenInstanceError, AttributeError)):
        budget.max_turns = 10  # type: ignore[misc]

    with pytest.raises((FrozenInstanceError, AttributeError)):
        budget.turns_reserved = 1  # type: ignore[misc]

    # Nonmutation on success
    next_budget = reserve_turn(budget, max_tokens=20)
    assert budget.turns_reserved == 0
    assert budget.requested_output_tokens_reserved == 0
    assert next_budget.turns_reserved == 1
    assert next_budget.requested_output_tokens_reserved == 20

    # Nonmutation on failure
    with pytest.raises(TurnBudgetExhaustedError):
        reserve_turn(budget, max_tokens=200)
    assert budget.turns_reserved == 0
    assert budget.requested_output_tokens_reserved == 0

    with pytest.raises(TurnBudgetValidationError):
        reserve_turn(budget, max_tokens=-5)
    assert budget.turns_reserved == 0
    assert budget.requested_output_tokens_reserved == 0


@pytest.mark.parametrize(
    "invalid_limit",
    [
        RaisingInt(5),
        True,
        False,
        5.0,
        "5",
        None,
        [5],
    ],
)
def test_invalid_limit_types_rejected_without_coercion(invalid_limit: object) -> None:
    with pytest.raises(TurnBudgetValidationError) as exc_info1:
        TurnBudget(max_turns=invalid_limit, max_requested_output_tokens=100)  # type: ignore[arg-type]
    assert str(exc_info1.value) == TURN_BUDGET_VALIDATION_ERROR_MESSAGE

    with pytest.raises(TurnBudgetValidationError) as exc_info2:
        TurnBudget(max_turns=10, max_requested_output_tokens=invalid_limit)  # type: ignore[arg-type]
    assert str(exc_info2.value) == TURN_BUDGET_VALIDATION_ERROR_MESSAGE


@pytest.mark.parametrize("invalid_val", [0, -1, -500])
def test_invalid_limit_values(invalid_val: int) -> None:
    with pytest.raises(TurnBudgetValidationError) as exc_info1:
        TurnBudget(max_turns=invalid_val, max_requested_output_tokens=100)
    assert str(exc_info1.value) == TURN_BUDGET_VALIDATION_ERROR_MESSAGE

    with pytest.raises(TurnBudgetValidationError) as exc_info2:
        TurnBudget(max_turns=10, max_requested_output_tokens=invalid_val)
    assert str(exc_info2.value) == TURN_BUDGET_VALIDATION_ERROR_MESSAGE


@pytest.mark.parametrize(
    "invalid_counter",
    [
        RaisingInt(1),
        True,
        False,
        1.5,
        "1",
        None,
    ],
)
def test_invalid_counter_types_rejected_without_coercion(invalid_counter: object) -> None:
    with pytest.raises(TurnBudgetValidationError) as exc_info1:
        TurnBudget(
            max_turns=10,
            max_requested_output_tokens=100,
            turns_reserved=invalid_counter,  # type: ignore[arg-type]
            requested_output_tokens_reserved=10,
        )
    assert str(exc_info1.value) == TURN_BUDGET_VALIDATION_ERROR_MESSAGE

    with pytest.raises(TurnBudgetValidationError) as exc_info2:
        TurnBudget(
            max_turns=10,
            max_requested_output_tokens=100,
            turns_reserved=1,
            requested_output_tokens_reserved=invalid_counter,  # type: ignore[arg-type]
        )
    assert str(exc_info2.value) == TURN_BUDGET_VALIDATION_ERROR_MESSAGE


def test_impossible_and_inconsistent_counters() -> None:
    # Negative counters
    with pytest.raises(TurnBudgetValidationError):
        TurnBudget(max_turns=10, max_requested_output_tokens=100, turns_reserved=-1, requested_output_tokens_reserved=0)
    with pytest.raises(TurnBudgetValidationError):
        TurnBudget(max_turns=10, max_requested_output_tokens=100, turns_reserved=0, requested_output_tokens_reserved=-1)

    # Counters exceeding corresponding limits
    with pytest.raises(TurnBudgetValidationError):
        TurnBudget(max_turns=5, max_requested_output_tokens=100, turns_reserved=6, requested_output_tokens_reserved=10)
    with pytest.raises(TurnBudgetValidationError):
        TurnBudget(max_turns=5, max_requested_output_tokens=100, turns_reserved=1, requested_output_tokens_reserved=101)

    # Both zero together rule
    with pytest.raises(TurnBudgetValidationError):
        TurnBudget(max_turns=5, max_requested_output_tokens=100, turns_reserved=0, requested_output_tokens_reserved=10)
    with pytest.raises(TurnBudgetValidationError):
        TurnBudget(max_turns=5, max_requested_output_tokens=100, turns_reserved=1, requested_output_tokens_reserved=0)

    # requested_output_tokens_reserved >= turns_reserved rule
    with pytest.raises(TurnBudgetValidationError):
        TurnBudget(max_turns=10, max_requested_output_tokens=100, turns_reserved=5, requested_output_tokens_reserved=4)


@pytest.mark.parametrize(
    "invalid_budget",
    [
        None,
        "not-a-budget",
        123,
        {"max_turns": 5, "max_requested_output_tokens": 100},
    ],
)
def test_reserve_turn_invalid_budget_argument(invalid_budget: object) -> None:
    with pytest.raises(TurnBudgetValidationError) as exc_info:
        reserve_turn(invalid_budget, max_tokens=10)  # type: ignore[arg-type]
    assert str(exc_info.value) == TURN_BUDGET_VALIDATION_ERROR_MESSAGE


@pytest.mark.parametrize(
    "invalid_tokens",
    [
        RaisingInt(10),
        True,
        False,
        10.5,
        "10",
        None,
        0,
        -1,
        -50,
    ],
)
def test_reserve_turn_invalid_max_tokens_argument(invalid_tokens: object) -> None:
    budget = TurnBudget(max_turns=5, max_requested_output_tokens=100)
    with pytest.raises(TurnBudgetValidationError) as exc_info:
        reserve_turn(budget, max_tokens=invalid_tokens)  # type: ignore[arg-type]
    assert str(exc_info.value) == TURN_BUDGET_VALIDATION_ERROR_MESSAGE

    # Positional-only rejection for max_tokens (keyword-only parameter)
    with pytest.raises(TypeError):
        reserve_turn(budget, 10)  # type: ignore[call-arg]


def test_reservation_rejects_uninitialized_or_corrupted_state() -> None:
    uninitialized = object.__new__(TurnBudget)
    corrupted = TurnBudget(2, 10)
    object.__setattr__(corrupted, "turns_reserved", RaisingInt(1))

    for invalid in (uninitialized, corrupted):
        with pytest.raises(TurnBudgetValidationError, match="^Invalid agent turn budget$") as caught:
            reserve_turn(invalid, max_tokens=1)
        assert caught.value.__suppress_context__


def test_reserve_turn_validation_precedes_exhaustion_check() -> None:
    exhausted_budget = TurnBudget(max_turns=1, max_requested_output_tokens=10, turns_reserved=1, requested_output_tokens_reserved=10)
    assert exhausted_budget.remaining_turns == 0
    assert exhausted_budget.remaining_requested_output_tokens == 0

    # Invalid max_tokens raises validation error, not exhaustion error
    with pytest.raises(TurnBudgetValidationError) as exc_info1:
        reserve_turn(exhausted_budget, max_tokens=0)
    assert str(exc_info1.value) == TURN_BUDGET_VALIDATION_ERROR_MESSAGE

    with pytest.raises(TurnBudgetValidationError) as exc_info2:
        reserve_turn(exhausted_budget, max_tokens=True)  # type: ignore[arg-type]
    assert str(exc_info2.value) == TURN_BUDGET_VALIDATION_ERROR_MESSAGE

    with pytest.raises(TurnBudgetValidationError) as exc_info3:
        reserve_turn(exhausted_budget, max_tokens=-5)
    assert str(exc_info3.value) == TURN_BUDGET_VALIDATION_ERROR_MESSAGE


def test_constant_error_messages_cannot_be_overridden() -> None:
    val_err = TurnBudgetValidationError("canary_probe_argument", 123)
    assert str(val_err) == TURN_BUDGET_VALIDATION_ERROR_MESSAGE
    assert val_err.args == (TURN_BUDGET_VALIDATION_ERROR_MESSAGE,)
    assert repr(val_err) == f"TurnBudgetValidationError({TURN_BUDGET_VALIDATION_ERROR_MESSAGE!r})"

    exh_err = TurnBudgetExhaustedError("canary_probe_argument", 456)
    assert str(exh_err) == TURN_BUDGET_EXHAUSTED_ERROR_MESSAGE
    assert exh_err.args == (TURN_BUDGET_EXHAUSTED_ERROR_MESSAGE,)
    assert repr(exh_err) == f"TurnBudgetExhaustedError({TURN_BUDGET_EXHAUSTED_ERROR_MESSAGE!r})"


def test_no_clamping_or_partial_reservation() -> None:
    budget = TurnBudget(max_turns=3, max_requested_output_tokens=50)
    with pytest.raises(TurnBudgetExhaustedError) as exc_info:
        reserve_turn(budget, max_tokens=51)
    assert str(exc_info.value) == TURN_BUDGET_EXHAUSTED_ERROR_MESSAGE

    # Ensure budget remains exactly at 0 reserved, not clamped to 50
    assert budget.turns_reserved == 0
    assert budget.requested_output_tokens_reserved == 0
    assert budget.remaining_requested_output_tokens == 50
