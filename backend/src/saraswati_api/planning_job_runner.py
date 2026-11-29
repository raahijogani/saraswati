"""Pure bounded contract for local planning execution."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Protocol

MAX_PLANNING_ITERATIONS = 5
_ALLOWED_RESULT_METADATA = frozenset(
    {"execution_mode", "instructional_content_generated", "iterations"}
)


class PlanningRunnerError(ValueError):
    """Raised when bounded planning cannot produce a valid local draft."""


class PlanningExecutionPaused(Exception):
    """Raised by an executor that requires user input before continuing."""


@dataclass(frozen=True, slots=True)
class PlanningRequest:
    """Minimal planning input; source documents and provider credentials are excluded."""

    topic: str
    target_concept_title: str | None = None
    target_concept_key: str | None = None


@dataclass(frozen=True, slots=True)
class LocalPlanDraft:
    """Small deterministic plan description, not generated instructional content."""

    target_concept_title: str
    lesson_plan_title: str


@dataclass(frozen=True, slots=True)
class PlanningRunResult:
    """Bounded executor result and allowlisted metadata."""

    draft: LocalPlanDraft
    iterations: int
    metadata: Mapping[str, str | bool | int]


class PlanningExecutor(Protocol):
    """One bounded deterministic planning step."""

    def step(
        self, request: PlanningRequest, iteration: int
    ) -> LocalPlanDraft | None: ...


class LocalDeterministicPlanningExecutor:
    """Create a clearly-labelled local placeholder without providers or source text."""

    def step(
        self, request: PlanningRequest, iteration: int
    ) -> LocalPlanDraft | None:
        if iteration != 1:
            return None
        title = (request.target_concept_title or request.topic)[:255].strip()
        return LocalPlanDraft(
            target_concept_title=title,
            lesson_plan_title=f"Local draft: {title}"[:255],
        )


def run_bounded_planning(
    request: PlanningRequest,
    executor: PlanningExecutor,
    *,
    max_iterations: int = MAX_PLANNING_ITERATIONS,
) -> PlanningRunResult:
    """Run at most five local executor steps and return only fixed safe metadata."""
    if not isinstance(request, PlanningRequest) or not callable(
        getattr(executor, "step", None)
    ):
        raise PlanningRunnerError("Invalid local planning configuration") from None
    if type(max_iterations) is not int or not 1 <= max_iterations <= MAX_PLANNING_ITERATIONS:
        raise PlanningRunnerError("Invalid local planning budget") from None

    for iteration in range(1, max_iterations + 1):
        draft = executor.step(request, iteration)
        if draft is None:
            continue
        if (
            type(draft) is not LocalPlanDraft
            or not draft.target_concept_title.strip()
            or len(draft.target_concept_title) > 255
            or not draft.lesson_plan_title.strip()
            or len(draft.lesson_plan_title) > 255
        ):
            raise PlanningRunnerError("Invalid local planning result") from None
        metadata: dict[str, str | bool | int] = {
            "execution_mode": "local_deterministic",
            "instructional_content_generated": False,
            "iterations": iteration,
        }
        if frozenset(metadata) != _ALLOWED_RESULT_METADATA:
            raise PlanningRunnerError("Invalid local planning metadata") from None
        return PlanningRunResult(
            draft=draft,
            iterations=iteration,
            metadata=metadata,
        )
    raise PlanningRunnerError("Local planning iteration budget exceeded") from None


__all__ = [
    "LocalDeterministicPlanningExecutor",
    "LocalPlanDraft",
    "MAX_PLANNING_ITERATIONS",
    "PlanningExecutionPaused",
    "PlanningExecutor",
    "PlanningRequest",
    "PlanningRunResult",
    "PlanningRunnerError",
    "run_bounded_planning",
]
