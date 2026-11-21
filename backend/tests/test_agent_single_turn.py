"""Deterministic unit tests for bounded agent single-turn composition helper.

Verifies:
- Public API exports, dataclass shape, slots, immutability, and post-init invariants.
- Module and function docstrings document cooperative cancellation, adapter waits/retries,
  no hard preemption, no billing guarantee, sequential usage, and external cancellation.
- Successful completion passes result by exact identity and invokes callback exactly once
  with the validated max_tokens positional argument.
- Input validation rejects noncallable complete, invalid budget, invalid max_tokens,
  exhausted budget, and invalid timeout before callback invocation, without mutating budget.
- Synchronous callback failure, asynchronous callback failure, and early provider TimeoutError
  return unavailable status with result=None while retaining the reserved budget.
- Monotonic local timeout expiration returns deadline_exceeded with result=None, retains
  the reserved budget, and executes callback cooperative cleanup.
- External task cancellation propagates asyncio.CancelledError untouched without returning
  an outcome.
- Chaining outcome budget across failed, timed-out, and successful attempts strictly bounds
  cumulative reservations without refund and prevents overspending.
"""

from __future__ import annotations

import asyncio
from dataclasses import FrozenInstanceError, is_dataclass
import inspect
import math

import pytest

from saraswati_api.ai.completion_deadline import (
    COMPLETION_DEADLINE_VALIDATION_ERROR_MESSAGE,
    CompletionDeadlineValidationError,
)
from saraswati_api.ai.models import ChatCompletionResult, Usage
import saraswati_api.ai.single_turn as single_turn_mod
from saraswati_api.ai.single_turn import (
    AgentTurnOutcome,
    AgentTurnStatus,
    run_agent_turn,
)
from saraswati_api.ai.turn_budget import (
    TURN_BUDGET_EXHAUSTED_ERROR_MESSAGE,
    TURN_BUDGET_VALIDATION_ERROR_MESSAGE,
    TurnBudget,
    TurnBudgetExhaustedError,
    TurnBudgetValidationError,
)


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


class SensitiveForeignError(Exception):
    """Foreign exception with sensitive fields that should never leak."""

    def __init__(self, secret: str) -> None:
        super().__init__(secret)
        self.secret = secret


# =============================================================================
# 1. Public API Exports, Dataclass Shape, Immutability, and Docstrings
# =============================================================================


def test_public_exports_and_dataclass_shape() -> None:
    assert is_dataclass(AgentTurnOutcome)
    assert hasattr(AgentTurnOutcome, "__slots__")

    budget = TurnBudget(max_turns=3, max_requested_output_tokens=300)
    outcome = AgentTurnOutcome.unavailable(budget)

    # Slotted: has no __dict__
    assert not hasattr(outcome, "__dict__")

    # Frozen: cannot mutate fields
    with pytest.raises((FrozenInstanceError, AttributeError)):
        outcome.status = "completed"  # type: ignore[misc]

    with pytest.raises((FrozenInstanceError, AttributeError)):
        outcome.result = ChatCompletionResult(content="hacked")  # type: ignore[misc]

    with pytest.raises((FrozenInstanceError, AttributeError)):
        outcome.budget = budget  # type: ignore[misc]

    assert inspect.iscoroutinefunction(run_agent_turn)
    assert single_turn_mod.__all__ == [
        "AgentTurnOutcome",
        "AgentTurnStatus",
        "run_agent_turn",
    ]


def test_agent_turn_outcome_invariants() -> None:
    budget = TurnBudget(max_turns=2, max_requested_output_tokens=200)
    result = ChatCompletionResult(content="ok")

    # Budget must be exact TurnBudget
    with pytest.raises(TypeError, match="exact TurnBudget"):
        AgentTurnOutcome(budget="not-a-budget", status="unavailable", result=None)  # type: ignore[arg-type]

    # Status must be valid Literal
    with pytest.raises(ValueError, match="Invalid AgentTurnOutcome.status"):
        AgentTurnOutcome(budget=budget, status="invalid_status", result=None)  # type: ignore[arg-type]

    # Completed status requires exact ChatCompletionResult
    with pytest.raises(ValueError, match="requires exact ChatCompletionResult"):
        AgentTurnOutcome(budget=budget, status="completed", result=None)

    with pytest.raises(ValueError, match="requires exact ChatCompletionResult"):
        subclass_result = DummyResultSubclass(content="subclass")
        AgentTurnOutcome(budget=budget, status="completed", result=subclass_result)

    # Non-completed status requires result=None
    with pytest.raises(ValueError, match="requires result=None"):
        AgentTurnOutcome(budget=budget, status="unavailable", result=result)

    with pytest.raises(ValueError, match="requires result=None"):
        AgentTurnOutcome(budget=budget, status="deadline_exceeded", result=result)

    # Valid creations via constructor and classmethods
    c1 = AgentTurnOutcome(budget=budget, status="completed", result=result)
    c2 = AgentTurnOutcome.completed(budget, result)
    assert c1 == c2
    assert hash(c1) == hash(c2)

    u1 = AgentTurnOutcome(budget=budget, status="unavailable", result=None)
    u2 = AgentTurnOutcome.unavailable(budget)
    assert u1 == u2

    d1 = AgentTurnOutcome(budget=budget, status="deadline_exceeded", result=None)
    d2 = AgentTurnOutcome.deadline_exceeded(budget)
    assert d1 == d2


@pytest.mark.parametrize("invalid_status", [[], "PRIVATE_STATUS_CANARY"])
def test_outcome_rejects_invalid_status_without_echoing_input(invalid_status: object) -> None:
    budget = TurnBudget(max_turns=1, max_requested_output_tokens=100)
    with pytest.raises(ValueError, match=r"^Invalid AgentTurnOutcome\.status$"):
        AgentTurnOutcome(budget=budget, status=invalid_status)  # type: ignore[arg-type]


def test_contract_docstring_requirements() -> None:
    for doc in (single_turn_mod.__doc__, run_agent_turn.__doc__):
        assert doc is not None
        lower = " ".join(doc.lower().split())
        assert "cooperative cancellation" in lower
        assert "hard preemption" in lower
        assert "billing" in lower
        assert "actual" in lower
        assert "sequential" in lower or "single-job" in lower
        assert "terminate the job" in lower or "terminating the job" in lower
        assert "original budget" in lower


# =============================================================================
# 2. Successful Turn Execution
# =============================================================================


@pytest.mark.anyio
async def test_success_turn_exact_identity_and_single_invocation() -> None:
    budget = TurnBudget(max_turns=3, max_requested_output_tokens=500)
    expected_result = ChatCompletionResult(
        content="Success content",
        role="assistant",
        finish_reason="stop",
        usage=Usage(prompt_tokens=10, completion_tokens=25, total_tokens=35),
        model="gpt-test",
    )
    invocations: list[int] = []

    async def fake_complete(max_tokens: int) -> ChatCompletionResult:
        invocations.append(max_tokens)
        await asyncio.sleep(0.001)
        return expected_result

    outcome = await run_agent_turn(
        budget,
        fake_complete,
        max_tokens=120,
        timeout_seconds=5.0,
    )

    assert invocations == [120]
    assert outcome.status == "completed"
    assert outcome.result is expected_result
    assert outcome.budget.turns_reserved == 1
    assert outcome.budget.requested_output_tokens_reserved == 120
    assert outcome.budget.remaining_turns == 2
    assert outcome.budget.remaining_requested_output_tokens == 380

    # Original budget is untouched
    assert budget.turns_reserved == 0
    assert budget.requested_output_tokens_reserved == 0


@pytest.mark.anyio
async def test_success_turn_positional_only_adapter() -> None:
    """Callback receiving only positional argument succeeds."""
    budget = TurnBudget(max_turns=2, max_requested_output_tokens=200)
    expected_result = ChatCompletionResult(content="positional ok")
    received_tokens: int | None = None

    async def positional_adapter(tokens: int, /) -> ChatCompletionResult:
        nonlocal received_tokens
        received_tokens = tokens
        return expected_result

    outcome = await run_agent_turn(
        budget,
        positional_adapter,
        max_tokens=85,
        timeout_seconds=2.0,
    )

    assert outcome.status == "completed"
    assert outcome.result is expected_result
    assert received_tokens == 85


# =============================================================================
# 3. Validation Before Callback Invocation and No Budget Mutation
# =============================================================================


@pytest.mark.anyio
@pytest.mark.parametrize(
    "invalid_complete",
    [None, "not_callable", 123, ["callable"], {"k": "v"}, object()],
)
async def test_noncallable_complete_rejected_before_reservation(
    invalid_complete: object,
) -> None:
    budget = TurnBudget(max_turns=2, max_requested_output_tokens=200)
    with pytest.raises(CompletionDeadlineValidationError) as exc_info:
        await run_agent_turn(
            budget,
            invalid_complete,  # type: ignore[arg-type]
            max_tokens=50,
            timeout_seconds=5.0,
        )
    assert exc_info.value.args == (COMPLETION_DEADLINE_VALIDATION_ERROR_MESSAGE,)
    assert budget.turns_reserved == 0
    assert budget.requested_output_tokens_reserved == 0


@pytest.mark.anyio
@pytest.mark.parametrize("invalid_budget", [None, "budget", 42, DummyInt(1)])
async def test_invalid_budget_rejected_without_calling_callback(
    invalid_budget: object,
) -> None:
    called = False

    async def adapter(max_tokens: int) -> ChatCompletionResult:
        nonlocal called
        called = True
        return ChatCompletionResult(content="ok")

    with pytest.raises(TurnBudgetValidationError) as exc_info:
        await run_agent_turn(
            invalid_budget,  # type: ignore[arg-type]
            adapter,
            max_tokens=50,
            timeout_seconds=5.0,
        )
    assert exc_info.value.args == (TURN_BUDGET_VALIDATION_ERROR_MESSAGE,)
    assert not called


@pytest.mark.anyio
@pytest.mark.parametrize(
    "invalid_max_tokens",
    [0, -1, -100, "50", 1.5, DummyInt(50), True, False],
)
async def test_invalid_max_tokens_rejected_without_calling_callback(
    invalid_max_tokens: object,
) -> None:
    budget = TurnBudget(max_turns=2, max_requested_output_tokens=200)
    called = False

    async def adapter(max_tokens: int) -> ChatCompletionResult:
        nonlocal called
        called = True
        return ChatCompletionResult(content="ok")

    with pytest.raises(TurnBudgetValidationError) as exc_info:
        await run_agent_turn(
            budget,
            adapter,
            max_tokens=invalid_max_tokens,  # type: ignore[arg-type]
            timeout_seconds=5.0,
        )
    assert exc_info.value.args == (TURN_BUDGET_VALIDATION_ERROR_MESSAGE,)
    assert not called
    assert budget.turns_reserved == 0


@pytest.mark.anyio
async def test_exhausted_turns_rejected_without_calling_callback() -> None:
    budget = TurnBudget(
        max_turns=1,
        max_requested_output_tokens=100,
        turns_reserved=1,
        requested_output_tokens_reserved=50,
    )
    called = False

    async def adapter(max_tokens: int) -> ChatCompletionResult:
        nonlocal called
        called = True
        return ChatCompletionResult(content="ok")

    with pytest.raises(TurnBudgetExhaustedError) as exc_info:
        await run_agent_turn(
            budget,
            adapter,
            max_tokens=10,
            timeout_seconds=5.0,
        )
    assert exc_info.value.args == (TURN_BUDGET_EXHAUSTED_ERROR_MESSAGE,)
    assert not called
    assert budget.turns_reserved == 1


@pytest.mark.anyio
async def test_exhausted_tokens_rejected_without_calling_callback() -> None:
    budget = TurnBudget(
        max_turns=3,
        max_requested_output_tokens=100,
        turns_reserved=1,
        requested_output_tokens_reserved=80,
    )
    called = False

    async def adapter(max_tokens: int) -> ChatCompletionResult:
        nonlocal called
        called = True
        return ChatCompletionResult(content="ok")

    with pytest.raises(TurnBudgetExhaustedError) as exc_info:
        await run_agent_turn(
            budget,
            adapter,
            max_tokens=25,  # 80 + 25 = 105 > 100
            timeout_seconds=5.0,
        )
    assert exc_info.value.args == (TURN_BUDGET_EXHAUSTED_ERROR_MESSAGE,)
    assert not called
    assert budget.turns_reserved == 1


@pytest.mark.anyio
@pytest.mark.parametrize(
    "invalid_timeout",
    [
        0.0,
        0,
        -1.0,
        -1,
        0.009,
        300.1,
        301,
        math.nan,
        math.inf,
        -math.inf,
        DummyFloat(5.0),
        DummyInt(5),
        "5.0",
        True,
        False,
        None,
    ],
)
async def test_invalid_timeout_rejected_without_calling_callback_and_no_budget_mutation(
    invalid_timeout: object,
) -> None:
    budget = TurnBudget(max_turns=2, max_requested_output_tokens=200)
    called = False

    async def adapter(max_tokens: int) -> ChatCompletionResult:
        nonlocal called
        called = True
        return ChatCompletionResult(content="ok")

    with pytest.raises(CompletionDeadlineValidationError) as exc_info:
        await run_agent_turn(
            budget,
            adapter,
            max_tokens=50,
            timeout_seconds=invalid_timeout,  # type: ignore[arg-type]
        )
    assert exc_info.value.args == (COMPLETION_DEADLINE_VALIDATION_ERROR_MESSAGE,)
    assert not called
    # Original budget remains unmutated
    assert budget.turns_reserved == 0
    assert budget.requested_output_tokens_reserved == 0


# =============================================================================
# 4. Failures Mapped to 'unavailable' Retaining Reserved Budget
# =============================================================================


@pytest.mark.anyio
async def test_sync_callback_exception_returns_unavailable_retaining_budget() -> None:
    budget = TurnBudget(max_turns=3, max_requested_output_tokens=300)

    def sync_exploding_adapter(max_tokens: int) -> ChatCompletionResult:
        raise SensitiveForeignError("SECRET_PRIVATE_API_TOKEN_999")

    outcome = await run_agent_turn(
        budget,
        sync_exploding_adapter,
        max_tokens=75,
        timeout_seconds=5.0,
    )

    assert outcome.status == "unavailable"
    assert outcome.result is None
    assert outcome.budget.turns_reserved == 1
    assert outcome.budget.requested_output_tokens_reserved == 75
    assert outcome.budget.remaining_turns == 2
    assert outcome.budget.remaining_requested_output_tokens == 225
    assert not hasattr(outcome, "secret")


@pytest.mark.anyio
async def test_async_callback_exception_returns_unavailable_retaining_budget() -> None:
    budget = TurnBudget(max_turns=3, max_requested_output_tokens=300)

    async def async_exploding_adapter(max_tokens: int) -> ChatCompletionResult:
        await asyncio.sleep(0.001)
        raise RuntimeError("database connection dropped")

    outcome = await run_agent_turn(
        budget,
        async_exploding_adapter,
        max_tokens=50,
        timeout_seconds=5.0,
    )

    assert outcome.status == "unavailable"
    assert outcome.result is None
    assert outcome.budget.turns_reserved == 1
    assert outcome.budget.requested_output_tokens_reserved == 50


@pytest.mark.anyio
async def test_provider_timeout_error_before_deadline_returns_unavailable() -> None:
    """An early TimeoutError from the provider is unavailable, not deadline_exceeded."""
    budget = TurnBudget(max_turns=3, max_requested_output_tokens=300)

    async def early_provider_timeout(max_tokens: int) -> ChatCompletionResult:
        await asyncio.sleep(0.001)
        raise TimeoutError("provider socket read timed out")

    outcome = await run_agent_turn(
        budget,
        early_provider_timeout,
        max_tokens=60,
        timeout_seconds=5.0,
    )

    assert outcome.status == "unavailable"
    assert outcome.result is None
    assert outcome.budget.turns_reserved == 1
    assert outcome.budget.requested_output_tokens_reserved == 60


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
async def test_non_exact_result_returns_unavailable_retaining_budget(
    invalid_result: object,
) -> None:
    budget = TurnBudget(max_turns=3, max_requested_output_tokens=300)

    async def adapter_bad_result(max_tokens: int) -> ChatCompletionResult:
        return invalid_result  # type: ignore[return-value]

    outcome = await run_agent_turn(
        budget,
        adapter_bad_result,
        max_tokens=40,
        timeout_seconds=5.0,
    )

    assert outcome.status == "unavailable"
    assert outcome.result is None
    assert outcome.budget.turns_reserved == 1
    assert outcome.budget.requested_output_tokens_reserved == 40


# =============================================================================
# 5. Monotonic Local Timeout Deadline Exceeded and Cooperative Cleanup
# =============================================================================


@pytest.mark.anyio
async def test_local_timeout_returns_deadline_exceeded_and_cleans_up() -> None:
    budget = TurnBudget(max_turns=3, max_requested_output_tokens=300)
    started = asyncio.Event()
    hang = asyncio.Event()
    cleanup_done = asyncio.Event()

    async def hanging_adapter(max_tokens: int) -> ChatCompletionResult:
        started.set()
        try:
            await hang.wait()
            return ChatCompletionResult(content="never reached")
        finally:
            cleanup_done.set()

    outcome = await run_agent_turn(
        budget,
        hanging_adapter,
        max_tokens=90,
        timeout_seconds=0.03,
    )

    await asyncio.wait_for(started.wait(), timeout=2.0)
    await asyncio.wait_for(cleanup_done.wait(), timeout=2.0)

    assert outcome.status == "deadline_exceeded"
    assert outcome.result is None
    assert outcome.budget.turns_reserved == 1
    assert outcome.budget.requested_output_tokens_reserved == 90
    assert outcome.budget.remaining_turns == 2
    assert outcome.budget.remaining_requested_output_tokens == 210


# =============================================================================
# 6. External Task Cancellation Propagation
# =============================================================================


@pytest.mark.anyio
async def test_external_cancellation_propagates_without_returned_outcome() -> None:
    """External task cancellation propagates asyncio.CancelledError untouched."""
    budget = TurnBudget(max_turns=3, max_requested_output_tokens=300)
    started = asyncio.Event()
    cleanup_done = asyncio.Event()
    adapter_task: asyncio.Task | None = None

    async def slow_adapter(max_tokens: int) -> ChatCompletionResult:
        nonlocal adapter_task
        adapter_task = asyncio.current_task()
        started.set()
        try:
            await asyncio.Event().wait()
            return ChatCompletionResult(content="done")
        finally:
            cleanup_done.set()

    task = asyncio.create_task(
        run_agent_turn(
            budget,
            slow_adapter,
            max_tokens=80,
            timeout_seconds=10.0,
        )
    )

    try:
        await asyncio.wait_for(started.wait(), timeout=5.0)
        task.cancel("job externally cancelled")

        with pytest.raises(asyncio.CancelledError) as caught:
            await asyncio.wait_for(task, timeout=5.0)

        assert caught.value.args == ("job externally cancelled",)
        assert adapter_task is task
        assert cleanup_done.is_set()
    finally:
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)


# =============================================================================
# 7. Budget Chaining Across Attempts Prevents Overspending
# =============================================================================


@pytest.mark.anyio
async def test_chaining_budget_prevents_overspending_across_attempts() -> None:
    """Carrying forward the outcome budget bounds cumulative reservations across all attempts."""
    initial_budget = TurnBudget(max_turns=3, max_requested_output_tokens=100)
    assert initial_budget.remaining_turns == 3
    assert initial_budget.remaining_requested_output_tokens == 100

    # Attempt 1: Fails (unavailable). Consumes 1 turn, 40 tokens.
    async def failing_attempt(max_tokens: int) -> ChatCompletionResult:
        raise RuntimeError("provider 500 internal error")

    outcome1 = await run_agent_turn(
        initial_budget,
        failing_attempt,
        max_tokens=40,
        timeout_seconds=2.0,
    )
    assert outcome1.status == "unavailable"
    assert outcome1.result is None
    b1 = outcome1.budget
    assert b1.turns_reserved == 1
    assert b1.requested_output_tokens_reserved == 40
    assert b1.remaining_turns == 2
    assert b1.remaining_requested_output_tokens == 60

    # Overspending check on b1: requesting 70 tokens when only 60 remain raises immediately
    overspend_called = False

    async def dummy_attempt(max_tokens: int) -> ChatCompletionResult:
        nonlocal overspend_called
        overspend_called = True
        return ChatCompletionResult(content="ok")

    with pytest.raises(TurnBudgetExhaustedError):
        await run_agent_turn(
            b1,
            dummy_attempt,
            max_tokens=70,
            timeout_seconds=2.0,
        )
    assert not overspend_called
    # b1 is unchanged
    assert b1.turns_reserved == 1
    assert b1.requested_output_tokens_reserved == 40

    # Attempt 2: Times out (deadline_exceeded). Consumes 1 turn, 30 tokens from b1.
    async def hanging_attempt(max_tokens: int) -> ChatCompletionResult:
        await asyncio.Event().wait()
        return ChatCompletionResult(content="late")

    outcome2 = await run_agent_turn(
        b1,
        hanging_attempt,
        max_tokens=30,
        timeout_seconds=0.03,
    )
    assert outcome2.status == "deadline_exceeded"
    assert outcome2.result is None
    b2 = outcome2.budget
    assert b2.turns_reserved == 2
    assert b2.requested_output_tokens_reserved == 70
    assert b2.remaining_turns == 1
    assert b2.remaining_requested_output_tokens == 30

    # Attempt 3: Succeeds. Consumes final turn and remaining 30 tokens from b2.
    success_result = ChatCompletionResult(content="final success")

    async def successful_attempt(max_tokens: int) -> ChatCompletionResult:
        return success_result

    outcome3 = await run_agent_turn(
        b2,
        successful_attempt,
        max_tokens=30,
        timeout_seconds=2.0,
    )
    assert outcome3.status == "completed"
    assert outcome3.result is success_result
    b3 = outcome3.budget
    assert b3.turns_reserved == 3
    assert b3.requested_output_tokens_reserved == 100
    assert b3.remaining_turns == 0
    assert b3.remaining_requested_output_tokens == 0

    # Attempt 4: Any further attempt on b3 is rejected as exhausted
    exhausted_called = False

    async def exhausted_attempt(max_tokens: int) -> ChatCompletionResult:
        nonlocal exhausted_called
        exhausted_called = True
        return ChatCompletionResult(content="exhausted")

    with pytest.raises(TurnBudgetExhaustedError):
        await run_agent_turn(
            b3,
            exhausted_attempt,
            max_tokens=10,
            timeout_seconds=2.0,
        )
    assert not exhausted_called
