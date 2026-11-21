"""Qualitative transport models for a future separate selected-concept read.

These models do not enforce ownership. At the HTTP boundary, map validation
failures to a constant public error rather than exposing errors() or json().
"""

from __future__ import annotations

from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, model_validator

class LearnerDimensionResponse(BaseModel):
    """Qualitative assessment state for a single learning dimension."""

    model_config = ConfigDict(
        strict=True,
        frozen=True,
        extra="forbid",
        hide_input_in_errors=True,
    )

    state: Literal["unknown", "not_applicable", "assessed"]
    description: str | None

    @model_validator(mode="after")
    def _validate_assessed_description(self) -> LearnerDimensionResponse:
        if self.state == "assessed" and (
            self.description is None or not self.description.strip()
        ):
            raise ValueError("An assessed dimension requires a nonblank description.")
        return self


class LearnerDimensionsResponse(BaseModel):
    """Five-dimensional qualitative assessment response model."""

    model_config = ConfigDict(
        strict=True,
        frozen=True,
        extra="forbid",
        hide_input_in_errors=True,
    )

    recognition: LearnerDimensionResponse
    conceptual_intuition: LearnerDimensionResponse
    formal_derivation: LearnerDimensionResponse
    problem_solving: LearnerDimensionResponse
    retention: LearnerDimensionResponse


class LearnerQualitativeResponse(BaseModel):
    """Standalone response schema for selected-concept qualitative learner evaluations."""

    model_config = ConfigDict(
        strict=True,
        frozen=True,
        extra="forbid",
        hide_input_in_errors=True,
    )

    concept_id: UUID
    dimensions: LearnerDimensionsResponse


__all__ = [
    "LearnerDimensionResponse",
    "LearnerDimensionsResponse",
    "LearnerQualitativeResponse",
]
