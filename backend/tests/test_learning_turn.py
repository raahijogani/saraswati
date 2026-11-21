"""Deterministic tests for thin learning turn composition helper.

Verifies:
- Integration with ChatCompletionClient and httpx.MockTransport (.invalid endpoint,
  no real creds) asserting serialized messages, exact user JSON payload, requested
  max_tokens, stream=False, exact result/usage, and budget counters.
- All four selected LearningRole enum members and default empty context use
  accepted messages without modifying static system prompts.
- Invalid role/text, non-callable callback, exhausted/invalid budget, and invalid
  timeout call adapter zero times.
- Callable callback validation occurs strictly first before message construction.
- Callback exceptions map to unavailable status and retain budget reservations.
- Deadline expiration maps to deadline_exceeded status and retains budget reservations.
- External task cancellation propagates asyncio.CancelledError untouched without
  spawning child tasks.
- Caller sequential budget lifecycle chaining across failure, deadline, and completion.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable
from contextlib import suppress
import json
from typing import Any

import httpx
import pytest

from saraswati_api.ai.client import ChatCompletionClient
from saraswati_api.ai.completion_deadline import (
    COMPLETION_DEADLINE_VALIDATION_ERROR_MESSAGE,
    CompletionDeadlineValidationError,
)
from saraswati_api.ai.config import ChatConfig
from saraswati_api.ai.learning_roles import (
    LEARNING_ROLE_INPUT_ERROR_MESSAGE,
    LearningRole,
    LearningRoleInputError,
    build_learning_role_messages,
)
from saraswati_api.ai.learning_turn import LearningCompletion, run_learning_turn
from saraswati_api.ai.models import (
    ChatCompletionResult,
    ChatMessage,
    ChatRole,
    Usage,
)
from saraswati_api.ai.single_turn import AgentTurnOutcome
from saraswati_api.ai.turn_budget import (
    TURN_BUDGET_EXHAUSTED_ERROR_MESSAGE,
    TURN_BUDGET_VALIDATION_ERROR_MESSAGE,
    TurnBudget,
    TurnBudgetExhaustedError,
    TurnBudgetValidationError,
    reserve_turn,
)


# =============================================================================
# 2. Focused Integration: ChatCompletionClient with httpx.MockTransport
# =============================================================================


@pytest.mark.anyio
async def test_chat_completion_client_mock_transport_integration() -> None:
    """Integration test with ChatCompletionClient and httpx.MockTransport.

    Asserts:
    - Exactly two serialized messages with exact roles and payload
    - User message content is JSON containing learner_request and context
    - max_tokens is passed accurately to the wire payload
    - stream is False
    - Exact ChatCompletionResult and Usage parsing
    - Budget counters reflect exact reservation without mutating original budget
    """
    captured_requests: list[dict[str, Any]] = []

    def mock_handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "POST"
        assert str(request.url) == "https://api.integration.test.invalid/v1/chat/completions"
        assert request.headers.get("Authorization") == "Bearer dummy-test-creds"
        assert request.headers.get("Content-Type") == "application/json"

        payload = json.loads(request.content.decode("utf-8"))
        captured_requests.append(payload)

        response_body = {
            "id": "chatcmpl-test-integration-123",
            "object": "chat.completion",
            "model": "test-learning-model",
            "choices": [
                {
                    "index": 0,
                    "message": {
                        "role": "assistant",
                        "content": "A recursion is a base case and an inductive step.",
                    },
                    "finish_reason": "stop",
                }
            ],
            "usage": {
                "prompt_tokens": 48,
                "completion_tokens": 16,
                "total_tokens": 64,
            },
        }
        return httpx.Response(200, json=response_body)

    transport = httpx.MockTransport(mock_handler)
    async with httpx.AsyncClient(transport=transport) as http_client:
        config = ChatConfig(
            base_url="https://api.integration.test.invalid/v1",
            model="test-learning-model",
            api_key="dummy-test-creds",
            timeout_seconds=10.0,
        )
        client = ChatCompletionClient(config, http_client=http_client)
        complete: LearningCompletion = client.complete

        initial_budget = TurnBudget(max_turns=3, max_requested_output_tokens=500)
        requested_tokens = 120

        outcome = await run_learning_turn(
            LearningRole.TEACHER,
            initial_budget,
            complete,
            learner_request="Explain mathematical induction",
            context="Reference: Chapter 2 discrete math",
            max_tokens=requested_tokens,
            timeout_seconds=5.0,
        )

        # Wire request assertions
        assert len(captured_requests) == 1
        req_payload = captured_requests[0]
        assert req_payload["model"] == "test-learning-model"
        assert req_payload["max_tokens"] == requested_tokens
        assert req_payload["stream"] is False

        # Two serialized messages: system then user
        messages = req_payload["messages"]
        assert len(messages) == 2
        assert messages[0]["role"] == "system"
        assert "Explain current concept in small grounded steps" in messages[0]["content"]

        assert messages[1]["role"] == "user"
        user_data = json.loads(messages[1]["content"])
        assert user_data == {
            "learner_request": "Explain mathematical induction",
            "context": "Reference: Chapter 2 discrete math",
        }

        # Outcome assertions
        assert outcome.status == "completed"
        assert outcome.result is not None
        assert outcome.result.content == "A recursion is a base case and an inductive step."
        assert outcome.result.role == "assistant"
        assert outcome.result.finish_reason == "stop"
        assert outcome.result.usage == Usage(
            prompt_tokens=48,
            completion_tokens=16,
            total_tokens=64,
        )

        # Budget assertions: exactly 1 turn and requested_tokens reserved
        assert outcome.budget.turns_reserved == 1
        assert outcome.budget.remaining_turns == 2
        assert outcome.budget.requested_output_tokens_reserved == requested_tokens
        assert outcome.budget.remaining_requested_output_tokens == 500 - requested_tokens

        # Original budget remains unmutated
        assert initial_budget.turns_reserved == 0
        assert initial_budget.remaining_turns == 3
        assert initial_budget.requested_output_tokens_reserved == 0
        assert initial_budget.remaining_requested_output_tokens == 500


# =============================================================================
# 3. All Four Roles and Default Empty Context
# =============================================================================


@pytest.mark.anyio
@pytest.mark.parametrize(
    "role",
    [
        LearningRole.PLANNER,
        LearningRole.PROBER,
        LearningRole.TEACHER,
        LearningRole.ASSESSOR,
    ],
)
async def test_all_four_roles_and_default_empty_context(role: LearningRole) -> None:
    """Verify all four roles use accepted messages without altering system text.

    Tests both default empty context and explicit empty context.
    """
    call_records: list[dict[str, Any]] = []

    async def fake_adapter(
        messages: tuple[ChatMessage, ChatMessage],
        *,
        max_tokens: int,
    ) -> ChatCompletionResult:
        call_records.append({"messages": messages, "max_tokens": max_tokens})
        return ChatCompletionResult(
            content=f"Response for {role}",
            role="assistant",
            finish_reason="stop",
        )

    budget = TurnBudget(max_turns=5, max_requested_output_tokens=1000)

    # 1. Test with default empty context (omitted keyword arg)
    outcome_default = await run_learning_turn(
        role,
        budget,
        fake_adapter,
        learner_request="Test prompt for role",
        max_tokens=80,
        timeout_seconds=5.0,
    )
    assert outcome_default.status == "completed"
    assert len(call_records) == 1

    expected_msgs_default = build_learning_role_messages(
        role,
        learner_request="Test prompt for role",
        context="",
    )
    rec1 = call_records[0]
    assert rec1["messages"] == expected_msgs_default
    assert rec1["messages"][0].role == ChatRole.SYSTEM
    assert rec1["messages"][0].content == expected_msgs_default[0].content
    assert rec1["messages"][1].role == ChatRole.USER
    assert json.loads(rec1["messages"][1].content) == {
        "learner_request": "Test prompt for role",
        "context": "",
    }
    assert rec1["max_tokens"] == 80

    # 2. Test with explicit context
    outcome_explicit = await run_learning_turn(
        role,
        outcome_default.budget,
        fake_adapter,
        learner_request="Test prompt with explicit ctx",
        context="Sample context payload",
        max_tokens=90,
        timeout_seconds=5.0,
    )
    assert outcome_explicit.status == "completed"
    assert len(call_records) == 2

    expected_msgs_explicit = build_learning_role_messages(
        role,
        learner_request="Test prompt with explicit ctx",
        context="Sample context payload",
    )
    rec2 = call_records[1]
    assert rec2["messages"] == expected_msgs_explicit
    assert rec2["messages"][0].role == ChatRole.SYSTEM
    assert rec2["messages"][0].content == expected_msgs_explicit[0].content
    assert rec2["messages"][1].role == ChatRole.USER
    assert json.loads(rec2["messages"][1].content) == {
        "learner_request": "Test prompt with explicit ctx",
        "context": "Sample context payload",
    }
    assert rec2["max_tokens"] == 90


# =============================================================================
# 4. Zero Adapter Invocation on Invalid Inputs / Budget / Timeout
# =============================================================================


class SpyAdapter:
    """Spy adapter that records all invocations."""

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    async def complete(
        self,
        messages: tuple[ChatMessage, ChatMessage],
        *,
        max_tokens: int,
    ) -> ChatCompletionResult:
        self.calls.append({"messages": messages, "max_tokens": max_tokens})
        return ChatCompletionResult(content="ok")


@pytest.mark.anyio
async def test_callable_validation_order() -> None:
    """Verify callable(complete) is validated FIRST using CompletionDeadlineValidationError.

    Even if role or learner_request is invalid, non-callable complete must raise
    CompletionDeadlineValidationError immediately.
    """
    budget = TurnBudget(max_turns=3, max_requested_output_tokens=300)

    # Non-callable complete with valid other args
    with pytest.raises(CompletionDeadlineValidationError) as exc_info:
        await run_learning_turn(
            LearningRole.PLANNER,
            budget,
            "not-a-callable",  # type: ignore[arg-type]
            learner_request="valid request",
            max_tokens=50,
            timeout_seconds=5.0,
        )
    assert str(exc_info.value) == COMPLETION_DEADLINE_VALIDATION_ERROR_MESSAGE

    # Non-callable complete with INVALID role and INVALID learner_request
    # Must raise CompletionDeadlineValidationError, NOT LearningRoleInputError!
    with pytest.raises(CompletionDeadlineValidationError) as exc_info:
        await run_learning_turn(
            "invalid-role",  # type: ignore[arg-type]
            budget,
            None,  # type: ignore[arg-type]
            learner_request="",
            max_tokens=50,
            timeout_seconds=5.0,
        )
    assert str(exc_info.value) == COMPLETION_DEADLINE_VALIDATION_ERROR_MESSAGE


@pytest.mark.anyio
@pytest.mark.parametrize(
    "invalid_role",
    [
        "teacher",  # plain str, not LearningRole enum
        "student",
        "",
        123,
        None,
    ],
)
async def test_invalid_role_calls_adapter_zero_times(invalid_role: Any) -> None:
    """Verify invalid role raises LearningRoleInputError and calls adapter zero times."""
    spy = SpyAdapter()
    budget = TurnBudget(max_turns=3, max_requested_output_tokens=300)

    with pytest.raises(LearningRoleInputError) as exc_info:
        await run_learning_turn(
            invalid_role,
            budget,
            spy.complete,
            learner_request="valid request",
            max_tokens=50,
            timeout_seconds=5.0,
        )
    assert str(exc_info.value) == LEARNING_ROLE_INPUT_ERROR_MESSAGE
    assert len(spy.calls) == 0


@pytest.mark.anyio
@pytest.mark.parametrize(
    "invalid_request",
    [
        "",  # empty
        "   \t\n",  # whitespace only
        "a" * 4097,  # exceeds 4096 code points
        12345,  # non-string
        None,
        "invalid\x00nul",  # NUL code point
        "invalid\ud800surrogate",  # lone surrogate
    ],
)
async def test_invalid_learner_request_calls_adapter_zero_times(
    invalid_request: Any,
) -> None:
    """Verify invalid learner_request raises LearningRoleInputError and calls adapter zero times."""
    spy = SpyAdapter()
    budget = TurnBudget(max_turns=3, max_requested_output_tokens=300)

    with pytest.raises(LearningRoleInputError) as exc_info:
        await run_learning_turn(
            LearningRole.TEACHER,
            budget,
            spy.complete,
            learner_request=invalid_request,
            max_tokens=50,
            timeout_seconds=5.0,
        )
    assert str(exc_info.value) == LEARNING_ROLE_INPUT_ERROR_MESSAGE
    assert len(spy.calls) == 0


@pytest.mark.anyio
@pytest.mark.parametrize(
    "invalid_context",
    [
        "c" * 32769,  # exceeds 32768 code points
        12345,  # non-string
        None,
        "ctx\x00nul",  # NUL code point
        "ctx\ud800surrogate",  # lone surrogate
    ],
)
async def test_invalid_context_calls_adapter_zero_times(invalid_context: Any) -> None:
    """Verify invalid context raises LearningRoleInputError and calls adapter zero times."""
    spy = SpyAdapter()
    budget = TurnBudget(max_turns=3, max_requested_output_tokens=300)

    with pytest.raises(LearningRoleInputError) as exc_info:
        await run_learning_turn(
            LearningRole.ASSESSOR,
            budget,
            spy.complete,
            learner_request="valid request",
            context=invalid_context,
            max_tokens=50,
            timeout_seconds=5.0,
        )
    assert str(exc_info.value) == LEARNING_ROLE_INPUT_ERROR_MESSAGE
    assert len(spy.calls) == 0


@pytest.mark.anyio
async def test_exhausted_budget_calls_adapter_zero_times() -> None:
    """Verify exhausted budget raises TurnBudgetExhaustedError and calls adapter zero times."""
    spy = SpyAdapter()
    base_budget = TurnBudget(max_turns=1, max_requested_output_tokens=100)
    exhausted_budget = reserve_turn(base_budget, max_tokens=100)
    assert exhausted_budget.remaining_turns == 0

    with pytest.raises(TurnBudgetExhaustedError) as exc_info:
        await run_learning_turn(
            LearningRole.PLANNER,
            exhausted_budget,
            spy.complete,
            learner_request="valid request",
            max_tokens=10,
            timeout_seconds=5.0,
        )
    assert str(exc_info.value) == TURN_BUDGET_EXHAUSTED_ERROR_MESSAGE
    assert len(spy.calls) == 0

    # Token limit exhaustion
    budget_tokens = TurnBudget(max_turns=5, max_requested_output_tokens=100)
    reserved_tokens = reserve_turn(budget_tokens, max_tokens=90)
    with pytest.raises(TurnBudgetExhaustedError):
        await run_learning_turn(
            LearningRole.PROBER,
            reserved_tokens,
            spy.complete,
            learner_request="valid request",
            max_tokens=20,  # 90 + 20 > 100
            timeout_seconds=5.0,
        )
    assert len(spy.calls) == 0


@pytest.mark.anyio
@pytest.mark.parametrize(
    "invalid_budget",
    [
        "not-a-budget",
        123,
        None,
    ],
)
async def test_invalid_budget_calls_adapter_zero_times(invalid_budget: Any) -> None:
    """Verify invalid budget type raises TurnBudgetValidationError and calls adapter zero times."""
    spy = SpyAdapter()

    with pytest.raises(TurnBudgetValidationError) as exc_info:
        await run_learning_turn(
            LearningRole.PLANNER,
            invalid_budget,
            spy.complete,
            learner_request="valid request",
            max_tokens=50,
            timeout_seconds=5.0,
        )
    assert str(exc_info.value) == TURN_BUDGET_VALIDATION_ERROR_MESSAGE
    assert len(spy.calls) == 0


@pytest.mark.anyio
@pytest.mark.parametrize(
    "invalid_max_tokens",
    [
        0,
        -1,
        True,  # bool is int subclass
        "50",
    ],
)
async def test_invalid_max_tokens_calls_adapter_zero_times(
    invalid_max_tokens: Any,
) -> None:
    """Verify invalid max_tokens raises TurnBudgetValidationError and calls adapter zero times."""
    spy = SpyAdapter()
    budget = TurnBudget(max_turns=3, max_requested_output_tokens=300)

    with pytest.raises(TurnBudgetValidationError) as exc_info:
        await run_learning_turn(
            LearningRole.PLANNER,
            budget,
            spy.complete,
            learner_request="valid request",
            max_tokens=invalid_max_tokens,
            timeout_seconds=5.0,
        )
    assert str(exc_info.value) == TURN_BUDGET_VALIDATION_ERROR_MESSAGE
    assert len(spy.calls) == 0


@pytest.mark.anyio
@pytest.mark.parametrize(
    "invalid_timeout",
    [
        0.0,
        -5.0,
        0.005,  # below 0.01s min
        301.0,  # above 300s max
        float("nan"),
        float("inf"),
        "5.0",
    ],
)
async def test_invalid_timeout_calls_adapter_zero_times(invalid_timeout: Any) -> None:
    """Verify invalid timeout raises CompletionDeadlineValidationError and calls adapter zero times."""
    spy = SpyAdapter()
    budget = TurnBudget(max_turns=3, max_requested_output_tokens=300)

    with pytest.raises(CompletionDeadlineValidationError) as exc_info:
        await run_learning_turn(
            LearningRole.TEACHER,
            budget,
            spy.complete,
            learner_request="valid request",
            max_tokens=50,
            timeout_seconds=invalid_timeout,
        )
    assert str(exc_info.value) == COMPLETION_DEADLINE_VALIDATION_ERROR_MESSAGE
    assert len(spy.calls) == 0


# =============================================================================
# 5. Callback Exception Handling: Map to Unavailable & Retain Reservation
# =============================================================================


@pytest.mark.anyio
async def test_synchronous_callback_exception_maps_to_unavailable() -> None:
    """Verify synchronous exception inside callback returns unavailable status and retains reservation."""
    def failing_adapter(
        messages: tuple[ChatMessage, ChatMessage],
        *,
        max_tokens: int,
    ) -> Awaitable[ChatCompletionResult]:
        raise RuntimeError("Immediate sync failure inside adapter")

    budget = TurnBudget(max_turns=3, max_requested_output_tokens=300)
    outcome = await run_learning_turn(
        LearningRole.PLANNER,
        budget,
        failing_adapter,
        learner_request="Explain DAGs",
        max_tokens=100,
        timeout_seconds=5.0,
    )

    assert outcome.status == "unavailable"
    assert outcome.result is None
    assert outcome.budget.turns_reserved == 1
    assert outcome.budget.remaining_turns == 2
    assert outcome.budget.requested_output_tokens_reserved == 100
    assert outcome.budget.remaining_requested_output_tokens == 200

    # Original budget is unmutated
    assert budget.turns_reserved == 0


@pytest.mark.anyio
async def test_asynchronous_callback_exception_maps_to_unavailable() -> None:
    """Verify asynchronous exception inside callback returns unavailable status and retains reservation."""
    async def failing_async_adapter(
        messages: tuple[ChatMessage, ChatMessage],
        *,
        max_tokens: int,
    ) -> ChatCompletionResult:
        await asyncio.sleep(0)
        raise ConnectionResetError("Remote server disconnected")

    budget = TurnBudget(max_turns=2, max_requested_output_tokens=200)
    outcome = await run_learning_turn(
        LearningRole.PROBER,
        budget,
        failing_async_adapter,
        learner_request="Probe understanding of heap",
        max_tokens=75,
        timeout_seconds=5.0,
    )

    assert outcome.status == "unavailable"
    assert outcome.result is None
    assert outcome.budget.turns_reserved == 1
    assert outcome.budget.requested_output_tokens_reserved == 75


# =============================================================================
# 6. Deadline Expiration: Map to Deadline Exceeded & Retain Reservation
# =============================================================================


@pytest.mark.anyio
async def test_deadline_expiration_retains_reservation() -> None:
    """Verify timeout expiration returns deadline_exceeded and retains reservation."""
    cleanup_called = False

    async def slow_adapter(
        messages: tuple[ChatMessage, ChatMessage],
        *,
        max_tokens: int,
    ) -> ChatCompletionResult:
        nonlocal cleanup_called
        try:
            await asyncio.Future()
            pytest.fail("Deadline should interrupt the adapter")
        finally:
            cleanup_called = True

    budget = TurnBudget(max_turns=3, max_requested_output_tokens=300)
    outcome = await run_learning_turn(
        LearningRole.TEACHER,
        budget,
        slow_adapter,
        learner_request="Explain topological sort",
        max_tokens=60,
        timeout_seconds=0.01,
    )

    assert outcome.status == "deadline_exceeded"
    assert outcome.result is None
    assert outcome.budget.turns_reserved == 1
    assert outcome.budget.remaining_turns == 2
    assert outcome.budget.requested_output_tokens_reserved == 60
    assert outcome.budget.remaining_requested_output_tokens == 240
    assert cleanup_called is True

    # Original budget is unmutated
    assert budget.turns_reserved == 0


# =============================================================================
# 7. External Cancellation: Unchanged Propagation & No Children Spawned
# =============================================================================


@pytest.mark.anyio
async def test_external_cancellation_propagates_and_spawns_no_children() -> None:
    """Verify external task cancellation propagates CancelledError and spawns no child tasks."""
    adapter_started: asyncio.Future[asyncio.Task[Any] | None] = asyncio.Future()
    cleanup_executed = False

    async def cooperative_adapter(
        messages: tuple[ChatMessage, ChatMessage],
        *,
        max_tokens: int,
    ) -> ChatCompletionResult:
        nonlocal cleanup_executed
        adapter_started.set_result(asyncio.current_task())
        try:
            await asyncio.Future()
            pytest.fail("Cancellation should interrupt the adapter")
        finally:
            cleanup_executed = True

    budget = TurnBudget(max_turns=3, max_requested_output_tokens=300)

    turn_task = asyncio.create_task(
        run_learning_turn(
            LearningRole.ASSESSOR,
            budget,
            cooperative_adapter,
            learner_request="Assess depth first search",
            max_tokens=50,
            timeout_seconds=5.0,
        )
    )

    try:
        assert await asyncio.wait_for(adapter_started, 2.0) is turn_task
        turn_task.cancel("external cancellation")
        with pytest.raises(asyncio.CancelledError, match="external cancellation"):
            await turn_task
        assert turn_task.cancelled()
        assert cleanup_executed is True
    finally:
        if not turn_task.done():
            turn_task.cancel()
            with suppress(asyncio.CancelledError):
                await turn_task


# =============================================================================
# 8. Sequential Budget Lifecycle Chaining
# =============================================================================


@pytest.mark.anyio
async def test_sequential_budget_lifecycle_chaining() -> None:
    """Verify caller carries returned budget sequentially across outcomes.

    Sequence:
    1. Turn 1 fails (unavailable) -> budget retains turn 1
    2. Turn 2 times out (deadline_exceeded) -> budget retains turn 2
    3. Turn 3 completes successfully -> budget retains turn 3
    4. Turn 4 exceeds max_turns (3) -> raises TurnBudgetExhaustedError
    """
    turn_step = 0

    async def stepwise_adapter(
        messages: tuple[ChatMessage, ChatMessage],
        *,
        max_tokens: int,
    ) -> ChatCompletionResult:
        nonlocal turn_step
        turn_step += 1
        if turn_step == 1:
            raise RuntimeError("Step 1 failure")
        elif turn_step == 2:
            await asyncio.Future()
            pytest.fail("Deadline should interrupt the adapter")
        elif turn_step == 3:
            return ChatCompletionResult(
                content="Step 3 success",
                role="assistant",
                finish_reason="stop",
            )
        raise AssertionError("Should not reach turn 4")

    budget = TurnBudget(max_turns=3, max_requested_output_tokens=300)

    # Turn 1: Failure -> unavailable
    outcome1 = await run_learning_turn(
        LearningRole.PLANNER,
        budget,
        stepwise_adapter,
        learner_request="Request 1",
        max_tokens=50,
        timeout_seconds=2.0,
    )
    assert outcome1.status == "unavailable"
    assert outcome1.budget.turns_reserved == 1
    assert outcome1.budget.requested_output_tokens_reserved == 50

    # Turn 2: Timeout -> deadline_exceeded
    outcome2 = await run_learning_turn(
        LearningRole.PROBER,
        outcome1.budget,
        stepwise_adapter,
        learner_request="Request 2",
        max_tokens=60,
        timeout_seconds=0.01,
    )
    assert outcome2.status == "deadline_exceeded"
    assert outcome2.budget.turns_reserved == 2
    assert outcome2.budget.requested_output_tokens_reserved == 110

    # Turn 3: Success -> completed
    outcome3 = await run_learning_turn(
        LearningRole.TEACHER,
        outcome2.budget,
        stepwise_adapter,
        learner_request="Request 3",
        max_tokens=70,
        timeout_seconds=2.0,
    )
    assert outcome3.status == "completed"
    assert outcome3.result is not None
    assert outcome3.result.content == "Step 3 success"
    assert outcome3.budget.turns_reserved == 3
    assert outcome3.budget.requested_output_tokens_reserved == 180
    assert outcome3.budget.remaining_turns == 0

    # Turn 4: Budget exhausted
    with pytest.raises(TurnBudgetExhaustedError):
        await run_learning_turn(
            LearningRole.ASSESSOR,
            outcome3.budget,
            stepwise_adapter,
            learner_request="Request 4",
            max_tokens=10,
            timeout_seconds=2.0,
        )


# =============================================================================
# 9. Exact Result Passthrough and No Temperature Override
# =============================================================================


@pytest.mark.anyio
async def test_exact_result_passthrough_and_no_temperature() -> None:
    """Verify result is passed by exact identity and temperature is not supplied."""
    expected_result = ChatCompletionResult(
        content="Exact result passthrough test",
        role="assistant",
        finish_reason="stop",
        usage=Usage(prompt_tokens=10, completion_tokens=5, total_tokens=15),
    )

    passed_kwargs: dict[str, Any] = {}

    def custom_complete(
        messages: tuple[ChatMessage, ChatMessage],
        *,
        max_tokens: int,
        **extra: Any,
    ) -> Awaitable[ChatCompletionResult]:
        passed_kwargs.update(extra)
        passed_kwargs["max_tokens"] = max_tokens

        async def coroutine() -> ChatCompletionResult:
            return expected_result

        return coroutine()

    budget = TurnBudget(max_turns=1, max_requested_output_tokens=100)
    outcome = await run_learning_turn(
        LearningRole.TEACHER,
        budget,
        custom_complete,
        learner_request="Check passthrough",
        max_tokens=42,
        timeout_seconds=2.0,
    )

    assert outcome.status == "completed"
    assert outcome.result is expected_result
    assert passed_kwargs == {"max_tokens": 42}
    assert "temperature" not in passed_kwargs
