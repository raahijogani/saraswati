from __future__ import annotations

import pytest

from saraswati_api.planning_job_runner import (
    LocalDeterministicPlanningExecutor,
    LocalPlanDraft,
    MAX_PLANNING_ITERATIONS,
    PlanningRequest,
    PlanningRunnerError,
    run_bounded_planning,
)


def test_local_executor_returns_explicitly_non_ai_draft_and_safe_metadata() -> None:
    result = run_bounded_planning(
        PlanningRequest(topic="Linear algebra", target_concept_title="Vector spaces"),
        LocalDeterministicPlanningExecutor(),
    )

    assert result.draft == LocalPlanDraft(
        target_concept_title="Vector spaces",
        lesson_plan_title="Local draft: Vector spaces",
    )
    assert result.iterations == 1
    assert dict(result.metadata) == {
        "execution_mode": "local_deterministic",
        "instructional_content_generated": False,
        "iterations": 1,
    }


def test_runner_stops_at_fixed_iteration_bound() -> None:
    class NoResultExecutor:
        def __init__(self) -> None:
            self.iterations: list[int] = []

        def step(self, request: PlanningRequest, iteration: int) -> None:
            self.iterations.append(iteration)
            return None

    executor = NoResultExecutor()
    with pytest.raises(PlanningRunnerError, match="iteration budget exceeded"):
        run_bounded_planning(PlanningRequest(topic="Topic"), executor)

    assert executor.iterations == list(range(1, MAX_PLANNING_ITERATIONS + 1))


def test_runner_rejects_unbounded_iteration_configuration() -> None:
    with pytest.raises(PlanningRunnerError):
        run_bounded_planning(
            PlanningRequest(topic="Topic"),
            LocalDeterministicPlanningExecutor(),
            max_iterations=MAX_PLANNING_ITERATIONS + 1,
        )
