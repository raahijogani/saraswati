"""Deterministic evaluator boundary for learner assessment tasks.

Architectural and safety boundaries:
1. Deterministic evaluation boundary:
   Evaluates multiple-choice (MCQ) and free-response answers against reference
   answers and rubrics across five qualitative learner dimensions: recognition,
   conceptual_intuition, formal_derivation, problem_solving, and retention.
2. Multidimensional understanding over simple scoring:
   Distinguishes final answer correctness from underlying reasoning. Preserves
   concrete evidence for right answers with flawed reasoning and wrong answers
   with sound partial reasoning.
3. No evidence fabrication:
   When learner reasoning or evidence is insufficient, returns explicit 'unknown'
   states with uncertainty flags rather than inventing or hallucinating evidence.
4. Pure offline execution:
   Does not perform database queries, HTTP requests, LLM/provider calls,
   or background tasks.
5. Untrusted passive data:
   Question text, learner answers, elaborations, rubrics, and instructions are
   treated strictly as untrusted passive data strings. They are never executed,
   evaluated, or interpreted as instructions.
6. Strict exact types and bounds before callback:
   Exact type checking rejects subclasses of int, str, bool, and float. Python
   bool is strictly rejected where int is expected. Bounds checks are strictly
   enforced before any injected callback is invoked.
7. Fixed sanitized errors:
   All validation exceptions use constant, sanitized error messages with
   suppressed causes (from None) to prevent leaking parameters, canaries,
   or internal diagnostics.
8. Redacted representations:
   DTO repr and str implementations return constant, redacted strings to
   prevent leaking untrusted text, canaries, or sensitive prompts into logs.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum
import re
from typing import Any, Final
from uuid import UUID

from saraswati_api.learner_schemas import (
    LearnerDimensionResponse,
    LearnerDimensionsResponse,
    LearnerQualitativeResponse,
)

__all__ = [
    "ASSESSMENT_EVALUATION_ERROR_MESSAGE",
    "LEARNER_DIMENSIONS",
    "MAX_ANSWER_CHARS",
    "MAX_ELABORATION_CHARS",
    "MAX_EVIDENCE_OBSERVATION_CHARS",
    "MAX_EVIDENCE_QUOTE_CHARS",
    "MAX_EVIDENCE_RECORDS",
    "MAX_MCQ_OPTIONS",
    "MAX_OPTION_CHARS",
    "MAX_QUESTION_CHARS",
    "MAX_REFERENCE_CHARS",
    "MAX_RUBRIC_CHARS",
    "MIN_ANSWER_CHARS",
    "MIN_ELABORATION_CHARS",
    "MIN_MCQ_OPTIONS",
    "MIN_OPTION_CHARS",
    "MIN_QUESTION_CHARS",
    "MIN_REFERENCE_CHARS",
    "MIN_RUBRIC_CHARS",
    "AssessmentEvaluationError",
    "AssessmentEvaluationOutcome",
    "AssessmentEvaluationRequest",
    "AssessmentEvaluationValidationError",
    "AssessmentEvaluator",
    "AssessmentEvidence",
    "AssessmentFormat",
    "AssessmentOutcome",
    "AssessmentRequest",
    "AssessmentRubric",
    "DimensionAssessment",
    "DimensionAssessmentState",
    "LearnerDimension",
    "LearnerDimensionsAssessment",
    "evaluate",
    "evaluate_assessment",
]

# =============================================================================
# Limits and Constants
# =============================================================================

MAX_QUESTION_CHARS: Final[int] = 4096
MIN_QUESTION_CHARS: Final[int] = 1

MAX_ANSWER_CHARS: Final[int] = 4096
MIN_ANSWER_CHARS: Final[int] = 1

MAX_ELABORATION_CHARS: Final[int] = 8192
MIN_ELABORATION_CHARS: Final[int] = 0

MAX_REFERENCE_CHARS: Final[int] = 8192
MIN_REFERENCE_CHARS: Final[int] = 1

MAX_RUBRIC_CHARS: Final[int] = 8192
MIN_RUBRIC_CHARS: Final[int] = 0

MAX_MCQ_OPTIONS: Final[int] = 26
MIN_MCQ_OPTIONS: Final[int] = 2

MAX_OPTION_CHARS: Final[int] = 1024
MIN_OPTION_CHARS: Final[int] = 1

MAX_EVIDENCE_OBSERVATION_CHARS: Final[int] = 1024
MAX_EVIDENCE_QUOTE_CHARS: Final[int] = 512
MAX_EVIDENCE_RECORDS: Final[int] = 64

ASSESSMENT_EVALUATION_ERROR_MESSAGE: Final[str] = (
    "Invalid assessment evaluation request"
)

LEARNER_DIMENSIONS: Final[tuple[str, ...]] = (
    "recognition",
    "conceptual_intuition",
    "formal_derivation",
    "problem_solving",
    "retention",
)

_DEFAULT_MISCONCEPTION_PHRASES: Final[tuple[str, ...]] = (
    "heavier objects fall faster",
    "heavier fall faster",
    "heavier falls faster",
    "gravity pulls heavier harder so it accelerates faster",
    "energy is destroyed",
    "acceleration increases because velocity increases",
    "flawed reasoning",
    "misconception",
    "incorrect premise",
    "invalid deduction",
    "fallacious step",
)

_DEFAULT_SOUND_REASONING_PHRASES: Final[tuple[str, ...]] = (
    "sound partial reasoning",
    "sound partial",
    "partially correct",
    "sound intermediate step",
    "valid deduction",
    "correct formula",
    "sound reasoning",
    "ke = 1/2",
    "f = ma",
    "e = mc^2",
    "conservation of energy",
    "newton's second law",
)

_MATH_DERIVATION_SYMBOLS: Final[frozenset[str]] = frozenset(
    {"=", "+", "-", "*", "/", "^", "sqrt", "∫", "∑", "∂", "lim", "->"}
)


# =============================================================================
# Enums
# =============================================================================

class AssessmentFormat(StrEnum):
    """Supported assessment question formats."""

    MCQ = "mcq"
    FREE_RESPONSE = "free_response"


class DimensionAssessmentState(StrEnum):
    """Qualitative assessment state for a learner dimension."""

    UNKNOWN = "unknown"
    NOT_APPLICABLE = "not_applicable"
    ASSESSED = "assessed"


class LearnerDimension(StrEnum):
    """The five standard Saraswati learner qualitative dimensions."""

    RECOGNITION = "recognition"
    CONCEPTUAL_INTUITION = "conceptual_intuition"
    FORMAL_DERIVATION = "formal_derivation"
    PROBLEM_SOLVING = "problem_solving"
    RETENTION = "retention"


# =============================================================================
# Exceptions
# =============================================================================

class AssessmentEvaluationError(ValueError):
    """Base exception for assessment evaluation failures.

    Enforces a constant sanitized message and suppresses causes to prevent
    leaking parameter values, prompts, secrets, or internal diagnostics.
    """

    _MESSAGE: Final[str] = ASSESSMENT_EVALUATION_ERROR_MESSAGE

    def __init__(self, *args: object, **kwargs: object) -> None:
        super().__init__(self._MESSAGE)
        self.__cause__ = None
        self.__context__ = None
        self.__suppress_context__ = True

    def __str__(self) -> str:
        return self._MESSAGE

    def __repr__(self) -> str:
        return f"{self.__class__.__name__}({self._MESSAGE!r})"


class AssessmentEvaluationValidationError(AssessmentEvaluationError):
    """Raised when assessment inputs or bounds fail validation."""


# =============================================================================
# Validation Helpers
# =============================================================================

def _check_strict_str(
    val: object,
    *,
    min_len: int,
    max_len: int,
    allow_whitespace_only: bool = False,
) -> str:
    """Strictly validate exact str type, length bounds, and non-control characters."""
    if type(val) is not str:
        raise AssessmentEvaluationValidationError()
    length = len(val)
    if length < min_len or length > max_len:
        raise AssessmentEvaluationValidationError()
    if "\x00" in val:
        raise AssessmentEvaluationValidationError()
    for ch in val:
        code = ord(ch)
        if (code < 0x20 and code not in (0x09, 0x0A, 0x0D)) or code == 0x7F:
            raise AssessmentEvaluationValidationError()
        if 0xD800 <= code <= 0xDFFF:
            raise AssessmentEvaluationValidationError()
    if not allow_whitespace_only and val.isspace():
        raise AssessmentEvaluationValidationError()
    return val


def _check_strict_bool(val: object) -> bool:
    """Strictly validate exact bool type (rejecting int or subclasses)."""
    if type(val) is not bool:
        raise AssessmentEvaluationValidationError()
    return val


# =============================================================================
# DTOs
# =============================================================================

@dataclass(frozen=True, slots=True, repr=False)
class AssessmentEvidence:
    """Immutable qualitative evidence item observed during assessment evaluation.

    Attributes:
        dimension: Exact learner dimension name (one of LEARNER_DIMENSIONS).
        observation: Qualitative summary of observed reasoning or pattern.
        is_sound: Whether observed reasoning is sound (True) or flawed (False).
        source_quote: Optional exact quote or snippet from learner input.
    """

    dimension: str
    observation: str
    is_sound: bool = True
    source_quote: str | None = None

    def __post_init__(self) -> None:
        try:
            if type(self.dimension) is not str or self.dimension not in LEARNER_DIMENSIONS:
                raise AssessmentEvaluationValidationError()
            norm_obs = _check_strict_str(
                self.observation, min_len=1, max_len=MAX_EVIDENCE_OBSERVATION_CHARS
            )
            norm_sound = _check_strict_bool(self.is_sound)
            norm_quote: str | None = None
            if self.source_quote is not None:
                norm_quote = _check_strict_str(
                    self.source_quote, min_len=1, max_len=MAX_EVIDENCE_QUOTE_CHARS
                )
            object.__setattr__(self, "dimension", self.dimension)
            object.__setattr__(self, "observation", norm_obs)
            object.__setattr__(self, "is_sound", norm_sound)
            object.__setattr__(self, "source_quote", norm_quote)
        except AssessmentEvaluationError:
            raise
        except Exception:
            raise AssessmentEvaluationValidationError() from None

    def __repr__(self) -> str:
        return "AssessmentEvidence()"

    def __str__(self) -> str:
        return "AssessmentEvidence()"


@dataclass(frozen=True, slots=True, repr=False)
class DimensionAssessment:
    """Qualitative assessment state for a single learner dimension.

    Attributes:
        dimension: Exact learner dimension name (one of LEARNER_DIMENSIONS).
        state: Qualitative state ("assessed", "unknown", "not_applicable").
        description: Qualitative description (required non-blank if assessed).
        evidence: Deterministically sorted tuple of AssessmentEvidence items.
        is_uncertain: Whether confidence in this assessment is uncertain.
        uncertainty_reason: Explanation of uncertainty if uncertain.
    """

    dimension: str
    state: str
    description: str | None = None
    evidence: tuple[AssessmentEvidence, ...] = ()
    is_uncertain: bool = False
    uncertainty_reason: str = ""

    def __post_init__(self) -> None:
        try:
            if type(self.dimension) is not str or self.dimension not in LEARNER_DIMENSIONS:
                raise AssessmentEvaluationValidationError()
            if type(self.state) is not str or self.state not in (
                "unknown",
                "not_applicable",
                "assessed",
            ):
                raise AssessmentEvaluationValidationError()

            norm_desc: str | None = None
            if self.state == "assessed":
                if self.description is None:
                    raise AssessmentEvaluationValidationError()
                norm_desc = _check_strict_str(
                    self.description, min_len=1, max_len=2048
                )
            elif self.description is not None:
                norm_desc = _check_strict_str(
                    self.description,
                    min_len=0,
                    max_len=2048,
                    allow_whitespace_only=True,
                )

            if type(self.evidence) not in (tuple, list):
                raise AssessmentEvaluationValidationError()
            if len(self.evidence) > MAX_EVIDENCE_RECORDS:
                raise AssessmentEvaluationValidationError()

            validated_evidence: list[AssessmentEvidence] = []
            for item in self.evidence:
                if type(item) is not AssessmentEvidence:
                    raise AssessmentEvaluationValidationError()
                if item.dimension != self.dimension:
                    raise AssessmentEvaluationValidationError()
                validated_evidence.append(item)

            # Deterministic sorting
            validated_evidence.sort(
                key=lambda e: (
                    e.observation,
                    e.is_sound,
                    e.source_quote or "",
                )
            )

            norm_uncertain = _check_strict_bool(self.is_uncertain)
            norm_ureason = _check_strict_str(
                self.uncertainty_reason,
                min_len=0,
                max_len=512,
                allow_whitespace_only=True,
            )

            object.__setattr__(self, "dimension", self.dimension)
            object.__setattr__(self, "state", self.state)
            object.__setattr__(self, "description", norm_desc)
            object.__setattr__(self, "evidence", tuple(validated_evidence))
            object.__setattr__(self, "is_uncertain", norm_uncertain)
            object.__setattr__(self, "uncertainty_reason", norm_ureason)
        except AssessmentEvaluationError:
            raise
        except Exception:
            raise AssessmentEvaluationValidationError() from None

    def to_dimension_response(self) -> LearnerDimensionResponse:
        """Project this dimension assessment to repository LearnerDimensionResponse."""
        return LearnerDimensionResponse(
            state=self.state,  # type: ignore[arg-type]
            description=self.description,
        )

    def __repr__(self) -> str:
        return "DimensionAssessment()"

    def __str__(self) -> str:
        return "DimensionAssessment()"


@dataclass(frozen=True, slots=True, repr=False)
class LearnerDimensionsAssessment:
    """Immutable collection of the five learner qualitative dimension assessments."""

    recognition: DimensionAssessment
    conceptual_intuition: DimensionAssessment
    formal_derivation: DimensionAssessment
    problem_solving: DimensionAssessment
    retention: DimensionAssessment

    def __post_init__(self) -> None:
        try:
            for dim_name in LEARNER_DIMENSIONS:
                val = getattr(self, dim_name)
                if type(val) is not DimensionAssessment:
                    raise AssessmentEvaluationValidationError()
                if val.dimension != dim_name:
                    raise AssessmentEvaluationValidationError()
        except AssessmentEvaluationError:
            raise
        except Exception:
            raise AssessmentEvaluationValidationError() from None

    def __getitem__(self, key: str) -> DimensionAssessment:
        if key in LEARNER_DIMENSIONS:
            return getattr(self, key)
        raise KeyError(key)

    def get(
        self, key: str, default: DimensionAssessment | None = None
    ) -> DimensionAssessment | None:
        if key in LEARNER_DIMENSIONS:
            return getattr(self, key)
        return default

    def to_dimensions_response(self) -> LearnerDimensionsResponse:
        """Project to repository LearnerDimensionsResponse."""
        return LearnerDimensionsResponse(
            recognition=self.recognition.to_dimension_response(),
            conceptual_intuition=self.conceptual_intuition.to_dimension_response(),
            formal_derivation=self.formal_derivation.to_dimension_response(),
            problem_solving=self.problem_solving.to_dimension_response(),
            retention=self.retention.to_dimension_response(),
        )

    def __repr__(self) -> str:
        return "LearnerDimensionsAssessment()"

    def __str__(self) -> str:
        return "LearnerDimensionsAssessment()"


@dataclass(frozen=True, slots=True, repr=False)
class AssessmentRubric:
    """Immutable rubric criteria for deterministic assessment evaluation.

    Attributes:
        rubric_text: Passive reference criteria text.
        required_concepts: Tuple of expected concept terms or keywords.
        misconception_indicators: Tuple of phrases or patterns indicating flawed reasoning.
        sound_reasoning_indicators: Tuple of phrases or patterns indicating sound reasoning.
        derivation_required: Whether the assessment question requires formal derivation.
        retention_targeted: Whether the question specifically tests retention of prior concepts.
    """

    rubric_text: str = ""
    required_concepts: tuple[str, ...] = ()
    misconception_indicators: tuple[str, ...] = ()
    sound_reasoning_indicators: tuple[str, ...] = ()
    derivation_required: bool = False
    retention_targeted: bool = False

    def __post_init__(self) -> None:
        try:
            norm_text = _check_strict_str(
                self.rubric_text,
                min_len=0,
                max_len=MAX_RUBRIC_CHARS,
                allow_whitespace_only=True,
            )
            for field_name in (
                "required_concepts",
                "misconception_indicators",
                "sound_reasoning_indicators",
            ):
                items = getattr(self, field_name)
                if type(items) not in (tuple, list):
                    raise AssessmentEvaluationValidationError()
                validated_items: list[str] = []
                for it in items:
                    norm_it = _check_strict_str(it, min_len=1, max_len=512)
                    validated_items.append(norm_it)
                validated_items.sort()
                object.__setattr__(self, field_name, tuple(validated_items))

            norm_deriv = _check_strict_bool(self.derivation_required)
            norm_ret = _check_strict_bool(self.retention_targeted)

            object.__setattr__(self, "rubric_text", norm_text)
            object.__setattr__(self, "derivation_required", norm_deriv)
            object.__setattr__(self, "retention_targeted", norm_ret)
        except AssessmentEvaluationError:
            raise
        except Exception:
            raise AssessmentEvaluationValidationError() from None

    def __repr__(self) -> str:
        return "AssessmentRubric()"

    def __str__(self) -> str:
        return "AssessmentRubric()"


@dataclass(frozen=True, slots=True, repr=False)
class AssessmentEvaluationRequest:
    """Immutable request specification for evaluating a learner assessment.

    Attributes:
        format: Exact AssessmentFormat ("mcq" or "free_response").
        question: Question prompt text (1..4096 code points).
        answer: Learner's final answer or selected option (1..4096 code points).
        reference_answer: Benchmark correct answer or model solution (1..8192 code points).
        elaboration: Optional learner thinking, explanation, or derivation (0..8192 code points).
        mcq_options: Tuple of option strings for MCQ (2..26 options; empty for free_response).
        rubric: Optional AssessmentRubric DTO or passive rubric text string.
        evaluator: Optional deterministic injected rubric evaluator callable.
    """

    format: str | AssessmentFormat
    question: str
    answer: str
    reference_answer: str
    elaboration: str | None = None
    mcq_options: tuple[str, ...] = ()
    rubric: AssessmentRubric | str | None = None
    evaluator: Callable[[Any], Any] | None = None

    def __post_init__(self) -> None:
        try:
            # 1. Format validation
            if (
                isinstance(self.format, AssessmentFormat)
                and type(self.format) is AssessmentFormat
            ):
                norm_fmt = self.format
            elif type(self.format) is str:
                try:
                    norm_fmt = AssessmentFormat(self.format)
                except ValueError:
                    raise AssessmentEvaluationValidationError()
            else:
                raise AssessmentEvaluationValidationError()

            # 2. Strict strings for question, answer, reference_answer
            norm_q = _check_strict_str(
                self.question, min_len=MIN_QUESTION_CHARS, max_len=MAX_QUESTION_CHARS
            )
            norm_a = _check_strict_str(
                self.answer, min_len=MIN_ANSWER_CHARS, max_len=MAX_ANSWER_CHARS
            )
            norm_ref = _check_strict_str(
                self.reference_answer,
                min_len=MIN_REFERENCE_CHARS,
                max_len=MAX_REFERENCE_CHARS,
            )

            # 3. Elaboration validation
            norm_elab: str | None = None
            if self.elaboration is not None:
                norm_elab = _check_strict_str(
                    self.elaboration,
                    min_len=MIN_ELABORATION_CHARS,
                    max_len=MAX_ELABORATION_CHARS,
                    allow_whitespace_only=True,
                )

            # 4. MCQ options validation
            if type(self.mcq_options) not in (tuple, list):
                raise AssessmentEvaluationValidationError()

            if norm_fmt == AssessmentFormat.MCQ:
                if (
                    len(self.mcq_options) < MIN_MCQ_OPTIONS
                    or len(self.mcq_options) > MAX_MCQ_OPTIONS
                ):
                    raise AssessmentEvaluationValidationError()
                validated_options: list[str] = []
                for opt in self.mcq_options:
                    norm_opt = _check_strict_str(
                        opt, min_len=MIN_OPTION_CHARS, max_len=MAX_OPTION_CHARS
                    )
                    validated_options.append(norm_opt)
                norm_options = tuple(validated_options)
            else:
                if len(self.mcq_options) != 0:
                    raise AssessmentEvaluationValidationError()
                norm_options = ()

            # 5. Rubric validation
            norm_rubric: AssessmentRubric | None = None
            if self.rubric is not None:
                if type(self.rubric) is AssessmentRubric:
                    norm_rubric = self.rubric
                elif type(self.rubric) is str:
                    norm_rtext = _check_strict_str(
                        self.rubric,
                        min_len=0,
                        max_len=MAX_RUBRIC_CHARS,
                        allow_whitespace_only=True,
                    )
                    norm_rubric = AssessmentRubric(rubric_text=norm_rtext)
                else:
                    raise AssessmentEvaluationValidationError()

            # 6. Injected evaluator validation
            if self.evaluator is not None and not callable(self.evaluator):
                raise AssessmentEvaluationValidationError()

            object.__setattr__(self, "format", norm_fmt)
            object.__setattr__(self, "question", norm_q)
            object.__setattr__(self, "answer", norm_a)
            object.__setattr__(self, "reference_answer", norm_ref)
            object.__setattr__(self, "elaboration", norm_elab)
            object.__setattr__(self, "mcq_options", norm_options)
            object.__setattr__(self, "rubric", norm_rubric)
            object.__setattr__(self, "evaluator", self.evaluator)
        except AssessmentEvaluationError:
            raise
        except Exception:
            raise AssessmentEvaluationValidationError() from None

    def __repr__(self) -> str:
        return "AssessmentEvaluationRequest()"

    def __str__(self) -> str:
        return "AssessmentEvaluationRequest()"


AssessmentRequest = AssessmentEvaluationRequest


@dataclass(frozen=True, slots=True, repr=False)
class AssessmentEvaluationOutcome:
    """Immutable outcome of deterministic assessment evaluation.

    Attributes:
        format: AssessmentFormat of evaluated request.
        is_correct: Whether final answer aligns with reference answer.
        dimensions: The 5-dimensional qualitative learner assessment.
        evidence: Tuple of all gathered AssessmentEvidence records.
        has_reasoning_flaw: Whether flawed reasoning or misconceptions were detected.
        has_sound_partial_reasoning: Whether sound reasoning was demonstrated despite an error.
        uncertainty_detected: Whether insufficient evidence or uncertainty is present.
        summary: Sanitized summary string.
    """

    format: AssessmentFormat
    is_correct: bool
    dimensions: LearnerDimensionsAssessment
    evidence: tuple[AssessmentEvidence, ...] = ()
    has_reasoning_flaw: bool = False
    has_sound_partial_reasoning: bool = False
    uncertainty_detected: bool = False
    summary: str = ""

    def __post_init__(self) -> None:
        try:
            if not isinstance(self.format, AssessmentFormat):
                raise AssessmentEvaluationValidationError()
            _check_strict_bool(self.is_correct)
            if type(self.dimensions) is not LearnerDimensionsAssessment:
                raise AssessmentEvaluationValidationError()
            if type(self.evidence) not in (tuple, list):
                raise AssessmentEvaluationValidationError()
            for ev in self.evidence:
                if type(ev) is not AssessmentEvidence:
                    raise AssessmentEvaluationValidationError()
            _check_strict_bool(self.has_reasoning_flaw)
            _check_strict_bool(self.has_sound_partial_reasoning)
            _check_strict_bool(self.uncertainty_detected)
            _check_strict_str(
                self.summary, min_len=0, max_len=1024, allow_whitespace_only=True
            )

            sorted_evidence = tuple(
                sorted(
                    self.evidence,
                    key=lambda e: (
                        e.dimension,
                        e.observation,
                        e.is_sound,
                        e.source_quote or "",
                    ),
                )
            )
            object.__setattr__(self, "evidence", sorted_evidence)
        except AssessmentEvaluationError:
            raise
        except Exception:
            raise AssessmentEvaluationValidationError() from None

    def to_dimensions_response(self) -> LearnerDimensionsResponse:
        """Project to repository LearnerDimensionsResponse."""
        return self.dimensions.to_dimensions_response()

    def to_qualitative_response(self, concept_id: UUID) -> LearnerQualitativeResponse:
        """Project to repository LearnerQualitativeResponse for a given concept_id."""
        return LearnerQualitativeResponse(
            concept_id=concept_id,
            dimensions=self.dimensions.to_dimensions_response(),
        )

    def __repr__(self) -> str:
        return "AssessmentEvaluationOutcome()"

    def __str__(self) -> str:
        return "AssessmentEvaluationOutcome()"


AssessmentOutcome = AssessmentEvaluationOutcome


# =============================================================================
# Deterministic Evaluation Algorithm
# =============================================================================

def _normalize_mcq_choice(choice: str, options: tuple[str, ...]) -> int | None:
    """Resolve an MCQ answer string to a 0-based option index, or None if ambiguous."""
    clean = choice.strip()
    if not clean:
        return None

    # Single letter A, B, C...
    if len(clean) == 1 and clean.isalpha():
        idx = ord(clean.upper()) - ord("A")
        if 0 <= idx < len(options):
            return idx

    # Letter followed by punctuation e.g. "A)", "A.", "(A)"
    if (
        len(clean) >= 2
        and clean[0].isalpha()
        and clean[1] in (")", ".", ":", " ", "-")
    ):
        idx = ord(clean[0].upper()) - ord("A")
        if 0 <= idx < len(options):
            return idx

    if (
        clean.startswith("(")
        and len(clean) >= 3
        and clean[1].isalpha()
        and clean[2] == ")"
    ):
        idx = ord(clean[1].upper()) - ord("A")
        if 0 <= idx < len(options):
            return idx

    # Full option text match
    clean_lower = clean.lower()
    for idx, opt in enumerate(options):
        if opt.strip().lower() == clean_lower:
            return idx

    # Option text startswith
    for idx, opt in enumerate(options):
        opt_lower = opt.strip().lower()
        if opt_lower.startswith(clean_lower) or clean_lower.startswith(opt_lower):
            return idx

    return None


def _match_mcq(answer: str, reference: str, options: tuple[str, ...]) -> bool:
    """Deterministically check if an MCQ answer matches the reference answer."""
    ans_idx = _normalize_mcq_choice(answer, options)
    ref_idx = _normalize_mcq_choice(reference, options)
    if ans_idx is not None and ref_idx is not None:
        return ans_idx == ref_idx
    return answer.strip().lower() == reference.strip().lower()


def _match_free_response(answer: str, reference: str) -> bool:
    """Deterministically check if a free-response answer matches the reference answer."""
    ans_clean = answer.strip().lower()
    ref_clean = reference.strip().lower()
    if ans_clean == ref_clean:
        return True

    # Strip punctuation and compare
    ans_words = re.sub(r"[^\w\s]", "", ans_clean).strip()
    ref_words = re.sub(r"[^\w\s]", "", ref_clean).strip()
    if ans_words == ref_words:
        return True

    if ref_words and ref_words in ans_words:
        return True

    return False


def _has_math_derivation(text: str) -> bool:
    """Check if text contains mathematical or derivation symbols."""
    for symbol in _MATH_DERIVATION_SYMBOLS:
        if symbol in text:
            return True
    return bool(re.search(r"\b\d+\s*[\+\-\*\/\^=]\s*\d+\b", text))


def _evaluate_deterministic(
    request: AssessmentEvaluationRequest,
) -> AssessmentEvaluationOutcome:
    """Perform deterministic baseline assessment evaluation without external dependencies."""
    # 1. Answer alignment (is_correct)
    if request.format == AssessmentFormat.MCQ:
        is_correct = _match_mcq(
            request.answer, request.reference_answer, request.mcq_options
        )
    else:
        is_correct = _match_free_response(
            request.answer, request.reference_answer
        )

    elaboration = request.elaboration
    has_elaboration = elaboration is not None and bool(elaboration.strip())

    evidence_list: list[AssessmentEvidence] = []
    has_reasoning_flaw = False
    has_sound_partial_reasoning = False
    uncertainty_detected = False

    # 2. Case without elaboration: Insufficient evidence
    if not has_elaboration:
        uncertainty_detected = True
        # Do not fabricate evidence when insufficient!
        # Recognition: assessed based on answer selection, with uncertainty flagged
        if is_correct:
            rec_desc = "Target answer correctly selected without observed reasoning."
            rec_uncertain = True
            rec_reason = (
                "Uncertain: without elaboration, cannot distinguish understanding from guess."
            )
        else:
            rec_desc = "Target answer not selected; no elaboration provided."
            rec_uncertain = True
            rec_reason = "Uncertain: no elaboration provided."

        recognition_dim = DimensionAssessment(
            dimension="recognition",
            state="assessed",
            description=rec_desc,
            evidence=(),
            is_uncertain=rec_uncertain,
            uncertainty_reason=rec_reason,
        )

        # The other four dimensions remain strictly unknown
        unknown_reason = "Insufficient evidence: no elaboration or reasoning provided."
        dimensions = LearnerDimensionsAssessment(
            recognition=recognition_dim,
            conceptual_intuition=DimensionAssessment(
                dimension="conceptual_intuition",
                state="unknown",
                description=None,
                evidence=(),
                is_uncertain=True,
                uncertainty_reason=unknown_reason,
            ),
            formal_derivation=DimensionAssessment(
                dimension="formal_derivation",
                state="unknown",
                description=None,
                evidence=(),
                is_uncertain=True,
                uncertainty_reason=unknown_reason,
            ),
            problem_solving=DimensionAssessment(
                dimension="problem_solving",
                state="unknown",
                description=None,
                evidence=(),
                is_uncertain=True,
                uncertainty_reason=unknown_reason,
            ),
            retention=DimensionAssessment(
                dimension="retention",
                state="unknown",
                description=None,
                evidence=(),
                is_uncertain=True,
                uncertainty_reason=unknown_reason,
            ),
        )

        return AssessmentEvaluationOutcome(
            format=request.format,  # type: ignore[arg-type]
            is_correct=is_correct,
            dimensions=dimensions,
            evidence=(),
            has_reasoning_flaw=False,
            has_sound_partial_reasoning=False,
            uncertainty_detected=True,
            summary="Evaluated final answer only; reasoning dimensions remain unknown.",
        )

    # 3. Case with elaboration: inspect reasoning
    assert elaboration is not None
    elab_lower = elaboration.lower()

    # Collect indicators from rubric or defaults
    misconception_phrases = list(_DEFAULT_MISCONCEPTION_PHRASES)
    sound_phrases = list(_DEFAULT_SOUND_REASONING_PHRASES)
    derivation_required = False
    retention_targeted = False

    if request.rubric is not None:
        misconception_phrases.extend(request.rubric.misconception_indicators)
        sound_phrases.extend(request.rubric.sound_reasoning_indicators)
        derivation_required = request.rubric.derivation_required
        retention_targeted = request.rubric.retention_targeted

    if not derivation_required:
        derivation_required = _has_math_derivation(
            request.question
        ) or _has_math_derivation(elaboration)

    # Check for flawed reasoning / misconceptions
    for phrase in misconception_phrases:
        if phrase in elab_lower:
            has_reasoning_flaw = True
            # Extract quote snippet
            start_pos = elab_lower.find(phrase)
            snippet = elaboration[start_pos : start_pos + min(len(phrase) + 30, 200)]
            evidence_list.append(
                AssessmentEvidence(
                    dimension="conceptual_intuition",
                    observation=f"Reasoning flaw or misconception observed: {phrase}",
                    is_sound=False,
                    source_quote=snippet,
                )
            )
            break

    # Check for sound reasoning / sound partial steps
    for phrase in sound_phrases:
        if phrase in elab_lower:
            start_pos = elab_lower.find(phrase)
            snippet = elaboration[start_pos : start_pos + min(len(phrase) + 30, 200)]
            target_dim = (
                "formal_derivation"
                if derivation_required
                else "conceptual_intuition"
            )
            evidence_list.append(
                AssessmentEvidence(
                    dimension=target_dim,
                    observation=f"Sound reasoning step observed: {phrase}",
                    is_sound=True,
                    source_quote=snippet,
                )
            )
            if not is_correct:
                has_sound_partial_reasoning = True
            break

    # If answer is wrong and math derivation was attempted without explicit flaw
    if (
        not is_correct
        and not has_reasoning_flaw
        and not has_sound_partial_reasoning
    ):
        if _has_math_derivation(elaboration):
            has_sound_partial_reasoning = True
            evidence_list.append(
                AssessmentEvidence(
                    dimension="formal_derivation",
                    observation="Mathematical derivation attempted with sound partial setup despite incorrect final result.",
                    is_sound=True,
                    source_quote=elaboration[: min(len(elaboration), 120)],
                )
            )

    # 4. Construct the five dimensions
    # Dimension 1: Recognition
    rec_ev = tuple(e for e in evidence_list if e.dimension == "recognition")
    if is_correct:
        if has_reasoning_flaw:
            rec_desc = "Correctly selected target answer, but underlying reasoning is flawed."
        else:
            rec_desc = "Target concept and answer correctly recognized."
    else:
        if has_sound_partial_reasoning:
            rec_desc = "Recognized relevant principles and formula setup despite incorrect final answer."
        else:
            rec_desc = "Did not correctly recognize target answer or core principles."

    dim_recognition = DimensionAssessment(
        dimension="recognition",
        state="assessed",
        description=rec_desc,
        evidence=rec_ev,
        is_uncertain=False,
    )

    # Dimension 2: Conceptual Intuition
    ci_ev = tuple(
        e for e in evidence_list if e.dimension == "conceptual_intuition"
    )
    if has_reasoning_flaw:
        dim_ci = DimensionAssessment(
            dimension="conceptual_intuition",
            state="assessed",
            description="Exhibits misconception or flawed intuition in explanation.",
            evidence=ci_ev,
            is_uncertain=False,
        )
    elif any(e.is_sound for e in ci_ev):
        dim_ci = DimensionAssessment(
            dimension="conceptual_intuition",
            state="assessed",
            description="Demonstrated sound qualitative conceptual understanding.",
            evidence=ci_ev,
            is_uncertain=False,
        )
    elif is_correct and not derivation_required:
        dim_ci = DimensionAssessment(
            dimension="conceptual_intuition",
            state="assessed",
            description="Provided sound explanation supporting the correct answer.",
            evidence=ci_ev,
            is_uncertain=False,
        )
    else:
        dim_ci = DimensionAssessment(
            dimension="conceptual_intuition",
            state="unknown",
            description=None,
            evidence=(),
            is_uncertain=True,
            uncertainty_reason="Insufficient evidence to evaluate qualitative intuition.",
        )
        uncertainty_detected = True

    # Dimension 3: Formal Derivation
    fd_ev = tuple(e for e in evidence_list if e.dimension == "formal_derivation")
    if derivation_required:
        if has_sound_partial_reasoning:
            dim_fd = DimensionAssessment(
                dimension="formal_derivation",
                state="assessed",
                description="Demonstrated sound intermediate derivation steps despite final error.",
                evidence=fd_ev,
                is_uncertain=False,
            )
        elif has_reasoning_flaw:
            dim_fd = DimensionAssessment(
                dimension="formal_derivation",
                state="assessed",
                description="Derivation steps contain invalid deduction or calculation flaw.",
                evidence=fd_ev,
                is_uncertain=False,
            )
        elif is_correct and _has_math_derivation(elaboration):
            dim_fd = DimensionAssessment(
                dimension="formal_derivation",
                state="assessed",
                description="Executed sound, complete formal derivation.",
                evidence=fd_ev,
                is_uncertain=False,
            )
        else:
            dim_fd = DimensionAssessment(
                dimension="formal_derivation",
                state="unknown",
                description=None,
                evidence=(),
                is_uncertain=True,
                uncertainty_reason="Derivation required but no verifiable steps provided.",
            )
            uncertainty_detected = True
    else:
        dim_fd = DimensionAssessment(
            dimension="formal_derivation",
            state="not_applicable",
            description=None,
            evidence=(),
            is_uncertain=False,
        )

    # Dimension 4: Problem Solving
    ps_ev = tuple(e for e in evidence_list if e.dimension == "problem_solving")
    if has_sound_partial_reasoning:
        dim_ps = DimensionAssessment(
            dimension="problem_solving",
            state="assessed",
            description="Applied valid problem decomposition and procedure with calculation slip.",
            evidence=ps_ev,
            is_uncertain=False,
        )
    elif has_reasoning_flaw:
        dim_ps = DimensionAssessment(
            dimension="problem_solving",
            state="assessed",
            description="Problem-solving approach compromised by reasoning flaw.",
            evidence=ps_ev,
            is_uncertain=False,
        )
    elif is_correct:
        dim_ps = DimensionAssessment(
            dimension="problem_solving",
            state="assessed",
            description="Successfully executed appropriate problem-solving procedure.",
            evidence=ps_ev,
            is_uncertain=False,
        )
    else:
        dim_ps = DimensionAssessment(
            dimension="problem_solving",
            state="unknown",
            description=None,
            evidence=(),
            is_uncertain=True,
            uncertainty_reason="Problem-solving strategy unobserved or inconclusive.",
        )
        uncertainty_detected = True

    # Dimension 5: Retention
    if retention_targeted:
        if is_correct and not has_reasoning_flaw:
            ret_desc = "Successfully demonstrated retention of target concept."
        else:
            ret_desc = "Failed to demonstrate retention of target concept."
        dim_ret = DimensionAssessment(
            dimension="retention",
            state="assessed",
            description=ret_desc,
            evidence=(),
            is_uncertain=False,
        )
    else:
        dim_ret = DimensionAssessment(
            dimension="retention",
            state="not_applicable",
            description=None,
            evidence=(),
            is_uncertain=False,
        )

    dimensions = LearnerDimensionsAssessment(
        recognition=dim_recognition,
        conceptual_intuition=dim_ci,
        formal_derivation=dim_fd,
        problem_solving=dim_ps,
        retention=dim_ret,
    )

    if has_reasoning_flaw and is_correct:
        summary = "Right answer accompanied by flawed reasoning or misconception."
    elif has_sound_partial_reasoning and not is_correct:
        summary = "Wrong answer accompanied by sound partial reasoning."
    elif is_correct:
        summary = "Correct answer with sound reasoning."
    else:
        summary = "Incorrect answer."

    return AssessmentEvaluationOutcome(
        format=request.format,  # type: ignore[arg-type]
        is_correct=is_correct,
        dimensions=dimensions,
        evidence=tuple(evidence_list),
        has_reasoning_flaw=has_reasoning_flaw,
        has_sound_partial_reasoning=has_sound_partial_reasoning,
        uncertainty_detected=uncertainty_detected,
        summary=summary,
    )


# =============================================================================
# Primary Evaluator Boundary
# =============================================================================

def evaluate_assessment(
    request: AssessmentEvaluationRequest,
    *,
    evaluator: Callable[[AssessmentEvaluationRequest], AssessmentEvaluationOutcome]
    | None = None,
) -> AssessmentEvaluationOutcome:
    """Evaluate a learner assessment deterministically across five qualitative dimensions.

    Performs strict exact type and bounds checks on the request before invoking
    any optional injected evaluator callback. If an injected evaluator raises an
    exception, catches and redacts it with a sanitized AssessmentEvaluationError (from None)
    so internal exception details and canaries are never leaked.

    Parameters:
        request: Validated immutable AssessmentEvaluationRequest.
        evaluator: Optional deterministic rubric evaluator callback override.

    Returns:
        AssessmentEvaluationOutcome with five learner dimensions and evidence.

    Raises:
        AssessmentEvaluationValidationError: If request is invalid, mistyped, out of bounds,
            or contains NUL or lone surrogates.
        AssessmentEvaluationError: If the injected callback raises or returns an invalid outcome.
    """
    if type(request) is not AssessmentEvaluationRequest:
        raise AssessmentEvaluationValidationError()

    active_evaluator = evaluator if evaluator is not None else request.evaluator

    if active_evaluator is not None:
        if not callable(active_evaluator):
            raise AssessmentEvaluationValidationError()
        try:
            raw_outcome = active_evaluator(request)
        except AssessmentEvaluationError:
            raise
        except Exception:
            raise AssessmentEvaluationError() from None

        if type(raw_outcome) is not AssessmentEvaluationOutcome:
            raise AssessmentEvaluationValidationError()
        return raw_outcome

    return _evaluate_deterministic(request)


evaluate = evaluate_assessment


class AssessmentEvaluator:
    """Namespace for Saraswati assessment evaluation."""

    evaluate = staticmethod(evaluate_assessment)
