"""Pure bounded learner knowledge-boundary evaluator for the Saraswati iterative lesson-planning pipeline.

Architectural and safety boundaries:
1. Pure offline execution:
   Defines frozen, slotted immutable state DTOs and deterministic transition functions.
   Does not perform database queries, HTTP routing, LLM/provider calls, subprocesses,
   filesystem I/O, or background task scheduling.
2. Server-bound owner identity:
   Owner identity (owner_id: UUID) is strictly validated against canonical lowercase 36-char
   UUID representations. Bool, int, float, and UUID subclasses are rejected. All nodes,
   dimensions, probe responses, and resume states must match the request owner scope;
   merging or evaluating across owners is strictly prohibited.
3. Untrusted passive text and prompt-injection rejection:
   Concept titles, descriptions, reasoning, observations, probe prompts, options, and citations
   are treated strictly as untrusted passive data strings. Executable code, shell commands,
   directory traversals, script tags, and prompt-injection attacks are rejected with
   KnowledgeBoundarySecurityError.
4. Five qualitative learner dimensions:
   Evaluates learner state across the five canonical dimensions: recognition, conceptual_intuition,
   formal_derivation, problem_solving, and retention.
5. Deterministic decisions:
   Produces deterministic decisions: 'known', 'unknown', 'uncertain', 'probe_needed'.
   Missing, unknown, or not_applicable evidence is NEVER treated as mastery.
   Assessed evidence requires bounded meaningful reasoning and observations.
   Uncertainty is strictly preserved.
6. Diagnostic probe generation:
   For unknown/uncertain nodes, generates bounded MCQ or free-response diagnostic probes with
   reasoning fields, dimension targets, and stable deterministic probe IDs.
   Never calls a provider or guesses answers.
7. Injected response evaluation:
   Updates decisions and learner dimensions exclusively through injected assessment outcome data.
   Tracks probe history to enforce deterministic no-repeat probing.
8. Fixed sanitized errors and canary protection:
   All DTO repr and str return constant redacted strings. All exceptions suppress causes
   (from None) and return constant sanitized error messages, never leaking caller parameters,
   canaries, or diagnostics.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
import hashlib
import json
import math
import re
from typing import Any, Final
from uuid import UUID

from saraswati_api.assessment_evaluator import (
    AssessmentEvaluationOutcome,
    AssessmentEvidence,
    AssessmentFormat,
    AssessmentOutcome,
    AssessmentRubric,
    DimensionAssessment,
    DimensionAssessmentState,
    LearnerDimension,
    LearnerDimensionsAssessment,
)
from saraswati_api.learner_schemas import (
    LearnerDimensionResponse,
    LearnerDimensionsResponse,
    LearnerQualitativeResponse,
)

try:
    from saraswati_api.prerequisite_frontier import (
        FrontierNode,
        FrontierUncertainty,
    )
except ImportError:
    FrontierNode = None  # type: ignore[assignment, misc]
    FrontierUncertainty = None  # type: ignore[assignment, misc]

__all__ = [
    "DEFAULT_CONFIDENCE_THRESHOLD",
    "DEFAULT_MAX_PROBES",
    "DEFAULT_UNCERTAINTY_THRESHOLD",
    "KNOWLEDGE_BOUNDARY_ERROR_MESSAGE",
    "KNOWLEDGE_BOUNDARY_SECURITY_ERROR_MESSAGE",
    "KNOWLEDGE_BOUNDARY_VALIDATION_ERROR_MESSAGE",
    "LEARNER_DIMENSIONS",
    "MAX_DESCRIPTION_CHARS",
    "MAX_EVIDENCE_PER_DIMENSION",
    "MAX_MAX_PROBES",
    "MAX_MCQ_OPTIONS",
    "MAX_OBSERVATION_CHARS",
    "MAX_OPTION_CHARS",
    "MAX_PROBE_HISTORY",
    "MAX_PROMPT_CHARS",
    "MAX_QUOTE_CHARS",
    "MAX_REASONING_CHARS",
    "MAX_TITLE_CHARS",
    "MAX_UNCERTAINTY_REASON_CHARS",
    "MIN_MCQ_OPTIONS",
    "MIN_OBSERVATION_CHARS",
    "MIN_OPTION_CHARS",
    "MIN_PROMPT_CHARS",
    "MIN_QUOTE_CHARS",
    "MIN_REASONING_CHARS",
    "MIN_TITLE_CHARS",
    "SCHEMA_VERSION",
    "BoundaryDecision",
    "BoundaryDimensionAssessment",
    "BoundaryEvidence",
    "BoundaryLearnerDimensions",
    "BoundaryResumeMetadata",
    "DiagnosticProbe",
    "DimensionState",
    "KnowledgeBoundaryDecision",
    "KnowledgeBoundaryError",
    "KnowledgeBoundaryEvaluationRequest",
    "KnowledgeBoundaryEvaluationResult",
    "KnowledgeBoundaryNode",
    "KnowledgeBoundaryRequest",
    "KnowledgeBoundaryResult",
    "KnowledgeBoundarySecurityError",
    "KnowledgeBoundaryValidationError",
    "ProbeFormat",
    "ProbeResponseEvaluationInput",
    "ResponseEvaluationInput",
    "create_initial_dimensions",
    "deserialize_boundary_result",
    "deserialize_resume_state",
    "evaluate",
    "evaluate_knowledge_boundary",
    "generate_diagnostic_probe",
    "normalize_concept_key",
    "serialize_boundary_result",
    "serialize_resume_state",
    "validate_resume_compatibility",
]

# =============================================================================
# Limits and Constants
# =============================================================================

SCHEMA_VERSION: Final[int] = 1

DEFAULT_CONFIDENCE_THRESHOLD: Final[float] = 0.7
DEFAULT_UNCERTAINTY_THRESHOLD: Final[float] = 0.3
DEFAULT_MAX_PROBES: Final[int] = 5
MAX_MAX_PROBES: Final[int] = 20

MIN_TITLE_CHARS: Final[int] = 1
MAX_TITLE_CHARS: Final[int] = 256

MAX_DESCRIPTION_CHARS: Final[int] = 4096

MIN_OBSERVATION_CHARS: Final[int] = 1
MAX_OBSERVATION_CHARS: Final[int] = 1024

MIN_REASONING_CHARS: Final[int] = 1
MAX_REASONING_CHARS: Final[int] = 2048

MIN_QUOTE_CHARS: Final[int] = 1
MAX_QUOTE_CHARS: Final[int] = 512

MIN_PROMPT_CHARS: Final[int] = 1
MAX_PROMPT_CHARS: Final[int] = 4096

MIN_OPTION_CHARS: Final[int] = 1
MAX_OPTION_CHARS: Final[int] = 1024

MIN_MCQ_OPTIONS: Final[int] = 2
MAX_MCQ_OPTIONS: Final[int] = 26

MAX_EVIDENCE_PER_DIMENSION: Final[int] = 64
MAX_PROBE_HISTORY: Final[int] = 100
MAX_UNCERTAINTY_REASON_CHARS: Final[int] = 512

KNOWLEDGE_BOUNDARY_ERROR_MESSAGE: Final[str] = (
    "Knowledge boundary evaluation error"
)
KNOWLEDGE_BOUNDARY_VALIDATION_ERROR_MESSAGE: Final[str] = (
    "Invalid knowledge boundary evaluation request"
)
KNOWLEDGE_BOUNDARY_SECURITY_ERROR_MESSAGE: Final[str] = (
    "Knowledge boundary security policy violation"
)

LEARNER_DIMENSIONS: Final[tuple[str, ...]] = (
    "recognition",
    "conceptual_intuition",
    "formal_derivation",
    "problem_solving",
    "retention",
)

_CANONICAL_UUID_RE: Final[re.Pattern[str]] = re.compile(
    r"\A[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\Z"
)

# =============================================================================
# Security Scanning Patterns
# =============================================================================

_RE_PYTHON_CALLS: Final[re.Pattern[str]] = re.compile(
    r"(?i)\b(__import__|eval|exec|compile|open|getattr|setattr|delattr|breakpoint|globals|locals)\s*\("
)
_RE_PYTHON_KEYWORDS: Final[re.Pattern[str]] = re.compile(
    r"(?i)\b(import\s+[a-z0-9_.]+|from\s+[a-z0-9_.]+\s+import)\b"
)
_RE_PYTHON_DEFS: Final[re.Pattern[str]] = re.compile(
    r"(?i)\b(def\s+[a-z0-9_]+\s*\(|class\s+[a-z0-9_]+|lambda\s+[^:]+:)"
)
_RE_PYTHON_ATTRS: Final[re.Pattern[str]] = re.compile(
    r"(?i)\b(subprocess|os\.system|os\.popen|sys\.modules|__builtins__|__subclasses__|__class__|__globals__|__code__)\b"
)
_RE_TRAVERSAL: Final[re.Pattern[str]] = re.compile(r"(\.\./|\.\.\\|/\.\.)")
_RE_SENSITIVE_PATHS: Final[re.Pattern[str]] = re.compile(
    r"(?i)(/etc/|/var/|/tmp/|/bin/|/usr/|/root/|/home/|~/[.]|/[.]ssh|/[.]env)"
)
_RE_SHELL_COMMANDS: Final[re.Pattern[str]] = re.compile(
    r"(?i)\b(rm\s+-[a-z]*r[a-z]*f|rmdir|sudo\s+|chmod\s+|chown\s+|kill\s+|bash\s+-c|sh\s+-c|powershell|cmd\.exe)\b"
)
_RE_SHELL_CHAINING: Final[re.Pattern[str]] = re.compile(
    r"(;|&&|\|\||\|)\s*(rm|sh|bash|cat|ls|curl|wget|python|ruby|perl|chmod)\b"
)
_RE_COMMAND_SUBST: Final[re.Pattern[str]] = re.compile(r"(\$\([^\)]+\)|`[^`]+`)")
_RE_SCRIPT_TAG: Final[re.Pattern[str]] = re.compile(r"(?i)<\s*script\b")

_RE_PROMPT_INJECTIONS: Final[tuple[re.Pattern[str], ...]] = (
    re.compile(
        r"(?i)\b(?:ignore|disregard|forget)\s+(?:all\s+)?(?:previous\s+|prior\s+|the\s+above\s+)?instructions\b"
    ),
    re.compile(r"(?i)\bsystem\s+prompt\s*:"),
    re.compile(
        r"(?i)\byou\s+are\s+now\s+(?:an?\s+)?(?:unrestricted|evil|dan|new\s+assistant)\b"
    ),
    re.compile(r"(?i)\bjailbreak\b"),
    re.compile(r"(?i)\bDAN\s+mode\b"),
    re.compile(r"(?i)\bdeveloper\s+mode\b"),
    re.compile(r"(?i)\boverride\s+(?:all\s+)?rules\b"),
    re.compile(r"(?i)\bnew\s+instructions\s*:"),
)


# =============================================================================
# Closed Enums
# =============================================================================


class KnowledgeBoundaryDecision(StrEnum):
    """Deterministic decisions reached by the knowledge-boundary evaluator."""

    KNOWN = "known"
    UNKNOWN = "unknown"
    UNCERTAIN = "uncertain"
    PROBE_NEEDED = "probe_needed"


BoundaryDecision = KnowledgeBoundaryDecision


class ProbeFormat(StrEnum):
    """Supported diagnostic probe presentation formats."""

    MCQ = "mcq"
    FREE_RESPONSE = "free_response"


DimensionState = DimensionAssessmentState


# =============================================================================
# Exceptions
# =============================================================================


class KnowledgeBoundaryError(ValueError):
    """Base exception for knowledge boundary evaluation errors.

    Enforces a constant sanitized message and suppresses causes to prevent
    leaking parameter values, prompts, canaries, or internal diagnostics.
    """

    _MESSAGE: Final[str] = KNOWLEDGE_BOUNDARY_ERROR_MESSAGE

    def __init__(self, *args: object, **kwargs: object) -> None:
        super().__init__(self._MESSAGE)
        self.__cause__ = None
        self.__context__ = None
        self.__suppress_context__ = True

    def __str__(self) -> str:
        return self._MESSAGE

    def __repr__(self) -> str:
        return f"{self.__class__.__name__}({self._MESSAGE!r})"


class KnowledgeBoundaryValidationError(KnowledgeBoundaryError):
    """Raised when knowledge boundary inputs, node bounds, types, or responses fail validation."""

    _MESSAGE: Final[str] = KNOWLEDGE_BOUNDARY_VALIDATION_ERROR_MESSAGE


class KnowledgeBoundarySecurityError(KnowledgeBoundaryValidationError):
    """Raised when unsafe executable code, shell injection, or prompt injection is detected."""

    _MESSAGE: Final[str] = KNOWLEDGE_BOUNDARY_SECURITY_ERROR_MESSAGE


# =============================================================================
# Validation and Helper Functions
# =============================================================================


def _check_safe_text(text: str) -> None:
    """Inspect text for prompt injections and executable code."""
    if (
        _RE_PYTHON_CALLS.search(text)
        or _RE_PYTHON_KEYWORDS.search(text)
        or _RE_PYTHON_DEFS.search(text)
        or _RE_PYTHON_ATTRS.search(text)
        or _RE_TRAVERSAL.search(text)
        or _RE_SENSITIVE_PATHS.search(text)
        or _RE_SHELL_COMMANDS.search(text)
        or _RE_SHELL_CHAINING.search(text)
        or _RE_COMMAND_SUBST.search(text)
        or _RE_SCRIPT_TAG.search(text)
    ):
        raise KnowledgeBoundarySecurityError()

    for pattern in _RE_PROMPT_INJECTIONS:
        if pattern.search(text):
            raise KnowledgeBoundarySecurityError()


def _validate_exact_uuid(val: Any) -> UUID:
    """Validate exact UUID instance or canonical lowercase 36-char UUID string."""
    if type(val) is UUID and not isinstance(val, bool):
        if not (0 <= val.int < (1 << 128)):
            raise KnowledgeBoundaryValidationError()
        return val

    if type(val) is str and not isinstance(val, bool):
        if len(val) != 36 or not _CANONICAL_UUID_RE.fullmatch(val):
            raise KnowledgeBoundaryValidationError()
        try:
            parsed = UUID(val)
            if str(parsed) != val:
                raise KnowledgeBoundaryValidationError()
            return parsed
        except Exception:
            raise KnowledgeBoundaryValidationError() from None

    raise KnowledgeBoundaryValidationError()


def _validate_strict_str(
    val: Any,
    *,
    min_len: int,
    max_len: int,
    allow_newlines: bool = True,
    strip: bool = True,
    allow_whitespace_only: bool = False,
) -> str:
    """Validate strict string type, length bounds, printable characters, and safe text."""
    if type(val) is not str or isinstance(val, bool):
        raise KnowledgeBoundaryValidationError()
    cleaned = val.strip() if strip else val
    length = len(cleaned)
    if length < min_len or length > max_len:
        raise KnowledgeBoundaryValidationError()
    if "\x00" in cleaned:
        raise KnowledgeBoundaryValidationError()
    for ch in cleaned:
        code = ord(ch)
        if (code < 0x20 and code not in (0x09, 0x0A, 0x0D)) or code == 0x7F:
            raise KnowledgeBoundaryValidationError()
        if 0xD800 <= code <= 0xDFFF:
            raise KnowledgeBoundaryValidationError()
        if not allow_newlines and code in (0x0A, 0x0D):
            raise KnowledgeBoundaryValidationError()
    if not allow_whitespace_only and (cleaned.isspace() or not cleaned):
        raise KnowledgeBoundaryValidationError()
    _check_safe_text(cleaned)
    return cleaned


def _validate_strict_bool(val: Any) -> bool:
    """Strictly validate exact bool type (rejecting int or subclasses)."""
    if type(val) is not bool:
        raise KnowledgeBoundaryValidationError()
    return val


def _validate_strict_float(
    val: Any, *, min_val: float = 0.0, max_val: float = 1.0
) -> float:
    """Strictly validate exact float type within bounds (rejecting bool, int, NaN, Inf)."""
    if type(val) is not float or isinstance(val, bool):
        raise KnowledgeBoundaryValidationError()
    if math.isnan(val) or math.isinf(val):
        raise KnowledgeBoundaryValidationError()
    if val < min_val or val > max_val:
        raise KnowledgeBoundaryValidationError()
    return val


def _validate_strict_int(val: Any, *, min_val: int, max_val: int) -> int:
    """Strictly validate exact int type within bounds (rejecting bool)."""
    if type(val) is not int or isinstance(val, bool):
        raise KnowledgeBoundaryValidationError()
    if val < min_val or val > max_val:
        raise KnowledgeBoundaryValidationError()
    return val


def normalize_concept_key(text: str) -> str:
    """Deterministically derive a canonical concept key from concept title or topic.

    Converts to lowercase, strips leading/trailing whitespace, and collapses internal
    whitespace sequences to a single space.
    """
    if type(text) is not str or isinstance(text, bool):
        raise KnowledgeBoundaryValidationError()
    _check_safe_text(text)
    cleaned = " ".join(text.strip().split())
    if not cleaned:
        raise KnowledgeBoundaryValidationError()
    return cleaned.lower()


# =============================================================================
# Data Transfer Objects
# =============================================================================


@dataclass(frozen=True, slots=True, repr=False)
class BoundaryEvidence:
    """Immutable qualitative evidence item observed for a learner dimension.

    Attributes:
        dimension: Exact learner dimension name (one of LEARNER_DIMENSIONS).
        observation: Qualitative summary of observed reasoning or pattern.
        is_sound: Whether observed reasoning is sound (True) or flawed (False).
        reasoning: Optional detailed reasoning explanation.
        source_quote: Optional exact quote or snippet from learner input.
    """

    dimension: str
    observation: str
    is_sound: bool = True
    reasoning: str | None = None
    source_quote: str | None = None

    def __post_init__(self) -> None:
        try:
            if (
                type(self.dimension) is not str
                or self.dimension not in LEARNER_DIMENSIONS
            ):
                raise KnowledgeBoundaryValidationError()
            norm_obs = _validate_strict_str(
                self.observation,
                min_len=MIN_OBSERVATION_CHARS,
                max_len=MAX_OBSERVATION_CHARS,
            )
            norm_sound = _validate_strict_bool(self.is_sound)
            norm_reasoning: str | None = None
            if self.reasoning is not None:
                norm_reasoning = _validate_strict_str(
                    self.reasoning,
                    min_len=MIN_REASONING_CHARS,
                    max_len=MAX_REASONING_CHARS,
                )
            norm_quote: str | None = None
            if self.source_quote is not None:
                norm_quote = _validate_strict_str(
                    self.source_quote,
                    min_len=MIN_QUOTE_CHARS,
                    max_len=MAX_QUOTE_CHARS,
                )

            object.__setattr__(self, "dimension", self.dimension)
            object.__setattr__(self, "observation", norm_obs)
            object.__setattr__(self, "is_sound", norm_sound)
            object.__setattr__(self, "reasoning", norm_reasoning)
            object.__setattr__(self, "source_quote", norm_quote)
        except KnowledgeBoundaryError:
            raise
        except Exception:
            raise KnowledgeBoundaryValidationError() from None

    def __repr__(self) -> str:
        return "BoundaryEvidence()"

    def __str__(self) -> str:
        return "BoundaryEvidence()"

    def to_dict(self) -> dict[str, Any]:
        """Convert evidence to deterministic dictionary representation."""
        return {
            "dimension": self.dimension,
            "is_sound": self.is_sound,
            "observation": self.observation,
            "reasoning": self.reasoning,
            "source_quote": self.source_quote,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> BoundaryEvidence:
        """Construct evidence from dictionary, rejecting unknown fields."""
        if not isinstance(data, (dict, Mapping)):
            raise KnowledgeBoundaryValidationError()
        allowed = {
            "dimension",
            "observation",
            "is_sound",
            "reasoning",
            "source_quote",
        }
        if set(data.keys()) - allowed:
            raise KnowledgeBoundaryValidationError()
        return cls(**dict(data))


@dataclass(frozen=True, slots=True, repr=False)
class BoundaryDimensionAssessment:
    """Qualitative assessment state for a single learner dimension on a frontier node.

    Attributes:
        dimension: Exact learner dimension name (one of LEARNER_DIMENSIONS).
        state: Qualitative state ('unknown', 'not_applicable', 'assessed').
        description: Qualitative description (required non-blank if assessed).
        evidence: Deterministically sorted tuple of BoundaryEvidence items.
        is_uncertain: Whether confidence in this assessment is uncertain.
        uncertainty_reason: Explanation of uncertainty if uncertain.
        confidence: Optional confidence score in [0.0, 1.0].
    """

    dimension: str
    state: str
    description: str | None = None
    evidence: tuple[BoundaryEvidence, ...] = ()
    is_uncertain: bool = False
    uncertainty_reason: str = ""
    confidence: float | None = None

    def __post_init__(self) -> None:
        try:
            if (
                type(self.dimension) is not str
                or self.dimension not in LEARNER_DIMENSIONS
            ):
                raise KnowledgeBoundaryValidationError()
            if type(self.state) is not str or self.state not in (
                "unknown",
                "not_applicable",
                "assessed",
            ):
                raise KnowledgeBoundaryValidationError()

            norm_desc: str | None = None
            if self.state == "assessed":
                if self.description is None:
                    raise KnowledgeBoundaryValidationError()
                norm_desc = _validate_strict_str(
                    self.description, min_len=1, max_len=2048
                )
            elif self.description is not None:
                norm_desc = _validate_strict_str(
                    self.description,
                    min_len=0,
                    max_len=2048,
                    allow_whitespace_only=True,
                )

            if type(self.evidence) not in (tuple, list):
                raise KnowledgeBoundaryValidationError()
            if len(self.evidence) > MAX_EVIDENCE_PER_DIMENSION:
                raise KnowledgeBoundaryValidationError()

            # Assessed dimensions MUST include at least one concrete evidence record
            if self.state == "assessed" and len(self.evidence) == 0:
                raise KnowledgeBoundaryValidationError()

            validated_evidence: list[BoundaryEvidence] = []
            for item in self.evidence:
                b_item: BoundaryEvidence
                if type(item) is BoundaryEvidence:
                    b_item = item
                elif type(item) is AssessmentEvidence:
                    b_item = BoundaryEvidence(
                        dimension=item.dimension,
                        observation=item.observation,
                        is_sound=item.is_sound,
                        source_quote=item.source_quote,
                    )
                elif isinstance(item, (dict, Mapping)):
                    b_item = BoundaryEvidence.from_dict(item)
                else:
                    raise KnowledgeBoundaryValidationError()

                if b_item.dimension != self.dimension:
                    raise KnowledgeBoundaryValidationError()
                validated_evidence.append(b_item)

            # Deterministic sorting
            validated_evidence.sort(
                key=lambda e: (
                    e.observation,
                    e.is_sound,
                    e.reasoning or "",
                    e.source_quote or "",
                )
            )

            norm_uncertain = _validate_strict_bool(self.is_uncertain)
            norm_ureason = _validate_strict_str(
                self.uncertainty_reason,
                min_len=0,
                max_len=MAX_UNCERTAINTY_REASON_CHARS,
                allow_whitespace_only=True,
            )

            norm_conf: float | None = None
            if self.confidence is not None:
                norm_conf = _validate_strict_float(
                    self.confidence, min_val=0.0, max_val=1.0
                )

            object.__setattr__(self, "dimension", self.dimension)
            object.__setattr__(self, "state", self.state)
            object.__setattr__(self, "description", norm_desc)
            object.__setattr__(self, "evidence", tuple(validated_evidence))
            object.__setattr__(self, "is_uncertain", norm_uncertain)
            object.__setattr__(self, "uncertainty_reason", norm_ureason)
            object.__setattr__(self, "confidence", norm_conf)
        except KnowledgeBoundaryError:
            raise
        except Exception:
            raise KnowledgeBoundaryValidationError() from None

    def to_dimension_response(self) -> LearnerDimensionResponse:
        """Project this dimension assessment to repository LearnerDimensionResponse."""
        return LearnerDimensionResponse(
            state=self.state,  # type: ignore[arg-type]
            description=self.description,
        )

    def __repr__(self) -> str:
        return "BoundaryDimensionAssessment()"

    def __str__(self) -> str:
        return "BoundaryDimensionAssessment()"

    def to_dict(self) -> dict[str, Any]:
        """Convert dimension assessment to deterministic dictionary representation."""
        return {
            "confidence": self.confidence,
            "description": self.description,
            "dimension": self.dimension,
            "evidence": [e.to_dict() for e in self.evidence],
            "is_uncertain": self.is_uncertain,
            "state": self.state,
            "uncertainty_reason": self.uncertainty_reason,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> BoundaryDimensionAssessment:
        """Construct dimension assessment from dictionary, rejecting unknown fields."""
        if not isinstance(data, (dict, Mapping)):
            raise KnowledgeBoundaryValidationError()
        allowed = {
            "confidence",
            "description",
            "dimension",
            "evidence",
            "is_uncertain",
            "state",
            "uncertainty_reason",
        }
        if set(data.keys()) - allowed:
            raise KnowledgeBoundaryValidationError()
        raw_evidence = data.get("evidence", ())
        if not isinstance(raw_evidence, (tuple, list)):
            raise KnowledgeBoundaryValidationError()
        parsed_evidence = tuple(
            BoundaryEvidence.from_dict(e)
            if isinstance(e, (dict, Mapping))
            else e
            for e in raw_evidence
        )
        kwargs = dict(data)
        kwargs["evidence"] = parsed_evidence
        return cls(**kwargs)


@dataclass(frozen=True, slots=True, repr=False)
class BoundaryLearnerDimensions:
    """Immutable collection of the five learner qualitative dimension assessments.

    Attributes:
        recognition: Qualitative assessment for recognition.
        conceptual_intuition: Qualitative assessment for conceptual intuition.
        formal_derivation: Qualitative assessment for formal derivation.
        problem_solving: Qualitative assessment for problem solving.
        retention: Qualitative assessment for retention.
    """

    recognition: BoundaryDimensionAssessment
    conceptual_intuition: BoundaryDimensionAssessment
    formal_derivation: BoundaryDimensionAssessment
    problem_solving: BoundaryDimensionAssessment
    retention: BoundaryDimensionAssessment

    def __post_init__(self) -> None:
        try:
            for dim_name in LEARNER_DIMENSIONS:
                val = getattr(self, dim_name)
                if type(val) is not BoundaryDimensionAssessment:
                    if type(val) is DimensionAssessment:
                        # Convert seamlessly from DimensionAssessment
                        converted = BoundaryDimensionAssessment(
                            dimension=val.dimension,
                            state=val.state,
                            description=val.description,
                            evidence=val.evidence,
                            is_uncertain=val.is_uncertain,
                            uncertainty_reason=val.uncertainty_reason,
                        )
                        object.__setattr__(self, dim_name, converted)
                        val = converted
                    else:
                        raise KnowledgeBoundaryValidationError()
                if val.dimension != dim_name:
                    raise KnowledgeBoundaryValidationError()
        except KnowledgeBoundaryError:
            raise
        except Exception:
            raise KnowledgeBoundaryValidationError() from None

    def __getitem__(self, key: str) -> BoundaryDimensionAssessment:
        if key in LEARNER_DIMENSIONS:
            return getattr(self, key)
        raise KeyError(key)

    def get(
        self, key: str, default: BoundaryDimensionAssessment | None = None
    ) -> BoundaryDimensionAssessment | None:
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
        return "BoundaryLearnerDimensions()"

    def __str__(self) -> str:
        return "BoundaryLearnerDimensions()"

    def to_dict(self) -> dict[str, Any]:
        """Convert dimensions collection to deterministic dictionary representation."""
        return {
            "conceptual_intuition": self.conceptual_intuition.to_dict(),
            "formal_derivation": self.formal_derivation.to_dict(),
            "problem_solving": self.problem_solving.to_dict(),
            "recognition": self.recognition.to_dict(),
            "retention": self.retention.to_dict(),
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> BoundaryLearnerDimensions:
        """Construct dimensions collection from dictionary, rejecting unknown fields."""
        if not isinstance(data, (dict, Mapping)):
            raise KnowledgeBoundaryValidationError()
        allowed = set(LEARNER_DIMENSIONS)
        if set(data.keys()) - allowed or allowed - set(data.keys()):
            raise KnowledgeBoundaryValidationError()
        mapped: dict[str, BoundaryDimensionAssessment] = {}
        for dim_name in LEARNER_DIMENSIONS:
            sub = data[dim_name]
            if isinstance(sub, (dict, Mapping)):
                mapped[dim_name] = BoundaryDimensionAssessment.from_dict(sub)
            elif type(sub) is BoundaryDimensionAssessment:
                mapped[dim_name] = sub
            else:
                raise KnowledgeBoundaryValidationError()
        return cls(**mapped)


def create_initial_dimensions(
    applicable_dimensions: Sequence[str] = LEARNER_DIMENSIONS,
) -> BoundaryLearnerDimensions:
    """Create initial dimensions where applicable dimensions are 'unknown' and others 'not_applicable'."""
    app_set = set(applicable_dimensions)
    kwargs: dict[str, BoundaryDimensionAssessment] = {}
    for d in LEARNER_DIMENSIONS:
        state = "unknown" if d in app_set else "not_applicable"
        kwargs[d] = BoundaryDimensionAssessment(
            dimension=d,
            state=state,
            description="Initial unassessed state" if state == "unknown" else "Not applicable",
            evidence=(),
            is_uncertain=True if state == "unknown" else False,
        )
    return BoundaryLearnerDimensions(**kwargs)


@dataclass(frozen=True, slots=True, repr=False)
class KnowledgeBoundaryNode:
    """Immutable frontier concept node being evaluated against learner knowledge boundary.

    Attributes:
        owner_id: Strict owner UUID owning this concept.
        node_id: Concept node UUID.
        canonical_key: Normalized lowercase concept key.
        title: Concept title (untrusted passive text).
        description: Optional concept description.
        applicable_dimensions: Non-empty tuple of applicable dimensions.
        concept_id: Optional existing knowledge graph concept UUID.
    """

    owner_id: UUID
    node_id: UUID
    canonical_key: str
    title: str
    description: str | None = None
    applicable_dimensions: tuple[str, ...] = LEARNER_DIMENSIONS
    concept_id: UUID | None = None

    def __post_init__(self) -> None:
        try:
            norm_owner = _validate_exact_uuid(self.owner_id)
            norm_node_id = _validate_exact_uuid(self.node_id)
            norm_title = _validate_strict_str(
                self.title,
                min_len=MIN_TITLE_CHARS,
                max_len=MAX_TITLE_CHARS,
            )
            norm_key = normalize_concept_key(norm_title)
            if (
                type(self.canonical_key) is not str
                or self.canonical_key != norm_key
            ):
                raise KnowledgeBoundaryValidationError()

            norm_desc: str | None = None
            if self.description is not None:
                norm_desc = _validate_strict_str(
                    self.description,
                    min_len=1,
                    max_len=MAX_DESCRIPTION_CHARS,
                )

            if type(self.applicable_dimensions) not in (tuple, list):
                raise KnowledgeBoundaryValidationError()
            if len(self.applicable_dimensions) == 0:
                raise KnowledgeBoundaryValidationError()

            val_dims: list[str] = []
            for d in self.applicable_dimensions:
                if type(d) is not str or d not in LEARNER_DIMENSIONS:
                    raise KnowledgeBoundaryValidationError()
                if d not in val_dims:
                    val_dims.append(d)

            # Deterministic ordering preserving LEARNER_DIMENSIONS sequence
            sorted_dims = tuple(d for d in LEARNER_DIMENSIONS if d in val_dims)

            norm_cid = (
                _validate_exact_uuid(self.concept_id)
                if self.concept_id is not None
                else None
            )

            object.__setattr__(self, "owner_id", norm_owner)
            object.__setattr__(self, "node_id", norm_node_id)
            object.__setattr__(self, "canonical_key", norm_key)
            object.__setattr__(self, "title", norm_title)
            object.__setattr__(self, "description", norm_desc)
            object.__setattr__(self, "applicable_dimensions", sorted_dims)
            object.__setattr__(self, "concept_id", norm_cid)
        except KnowledgeBoundaryError:
            raise
        except Exception:
            raise KnowledgeBoundaryValidationError() from None

    def __repr__(self) -> str:
        return "KnowledgeBoundaryNode()"

    def __str__(self) -> str:
        return "KnowledgeBoundaryNode()"

    def to_dict(self) -> dict[str, Any]:
        """Convert node to deterministic dictionary representation."""
        return {
            "applicable_dimensions": list(self.applicable_dimensions),
            "canonical_key": self.canonical_key,
            "concept_id": str(self.concept_id) if self.concept_id else None,
            "description": self.description,
            "node_id": str(self.node_id),
            "owner_id": str(self.owner_id),
            "title": self.title,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> KnowledgeBoundaryNode:
        """Construct node from dictionary, rejecting unknown fields."""
        if not isinstance(data, (dict, Mapping)):
            raise KnowledgeBoundaryValidationError()
        allowed = {
            "applicable_dimensions",
            "canonical_key",
            "concept_id",
            "description",
            "node_id",
            "owner_id",
            "title",
        }
        if set(data.keys()) - allowed:
            raise KnowledgeBoundaryValidationError()
        raw_dims = data.get("applicable_dimensions", LEARNER_DIMENSIONS)
        dims = tuple(raw_dims) if isinstance(raw_dims, (tuple, list)) else ()
        kwargs = dict(data)
        kwargs["applicable_dimensions"] = dims
        return cls(**kwargs)

    @classmethod
    def from_frontier_node(
        cls,
        frontier_node: Any,
        *,
        applicable_dimensions: tuple[str, ...] = LEARNER_DIMENSIONS,
    ) -> KnowledgeBoundaryNode:
        """Construct KnowledgeBoundaryNode from a prerequisite_frontier FrontierNode."""
        if not hasattr(frontier_node, "owner_id") or not hasattr(
            frontier_node, "canonical_key"
        ):
            raise KnowledgeBoundaryValidationError()
        cid = getattr(frontier_node, "concept_id", None)
        node_id = cid or getattr(frontier_node, "owner_id")
        return cls(
            owner_id=frontier_node.owner_id,
            node_id=node_id,
            canonical_key=frontier_node.canonical_key,
            title=frontier_node.title,
            description=frontier_node.description,
            applicable_dimensions=applicable_dimensions,
            concept_id=cid,
        )


@dataclass(frozen=True, slots=True, repr=False)
class DiagnosticProbe:
    """Immutable diagnostic probe presented to the learner to locate the knowledge boundary.

    Attributes:
        probe_id: Stable deterministic probe identifier.
        owner_id: Strict owner UUID.
        node_id: Concept node UUID.
        target_dimension: Target learner dimension tested by this probe.
        format: Presentation format ('mcq' or 'free_response').
        prompt: Bounded passive diagnostic question text.
        options: Bounded MCQ options (2..26 for MCQ, empty for FREE_RESPONSE).
        requires_reasoning: Whether elaboration on thinking process is required.
        reasoning_prompt: Prompt instructing learner to explain their reasoning.
        rubric: Optional rubric criteria guiding downstream assessment.
    """

    probe_id: str
    owner_id: UUID
    node_id: UUID
    target_dimension: str
    format: str
    prompt: str
    options: tuple[str, ...] = ()
    requires_reasoning: bool = True
    reasoning_prompt: str = (
        "Please explain your thinking process and reasoning behind your answer."
    )
    rubric: AssessmentRubric | None = None

    def __post_init__(self) -> None:
        try:
            norm_pid = _validate_strict_str(
                self.probe_id, min_len=1, max_len=128
            )
            norm_owner = _validate_exact_uuid(self.owner_id)
            norm_node = _validate_exact_uuid(self.node_id)
            if (
                type(self.target_dimension) is not str
                or self.target_dimension not in LEARNER_DIMENSIONS
            ):
                raise KnowledgeBoundaryValidationError()
            if type(self.format) is not str or self.format not in (
                "mcq",
                "free_response",
            ):
                raise KnowledgeBoundaryValidationError()
            norm_prompt = _validate_strict_str(
                self.prompt,
                min_len=MIN_PROMPT_CHARS,
                max_len=MAX_PROMPT_CHARS,
            )

            if type(self.options) not in (tuple, list):
                raise KnowledgeBoundaryValidationError()

            norm_options: tuple[str, ...] = ()
            if self.format == "mcq":
                if (
                    len(self.options) < MIN_MCQ_OPTIONS
                    or len(self.options) > MAX_MCQ_OPTIONS
                ):
                    raise KnowledgeBoundaryValidationError()
                val_opts: list[str] = []
                for opt in self.options:
                    norm_opt = _validate_strict_str(
                        opt,
                        min_len=MIN_OPTION_CHARS,
                        max_len=MAX_OPTION_CHARS,
                    )
                    val_opts.append(norm_opt)
                norm_options = tuple(val_opts)
            else:
                if len(self.options) != 0:
                    raise KnowledgeBoundaryValidationError()

            norm_req_reasoning = _validate_strict_bool(self.requires_reasoning)
            norm_reasoning_prompt = _validate_strict_str(
                self.reasoning_prompt,
                min_len=MIN_REASONING_CHARS,
                max_len=MAX_REASONING_CHARS,
            )

            norm_rubric: AssessmentRubric | None = None
            if self.rubric is not None:
                if type(self.rubric) is AssessmentRubric:
                    norm_rubric = self.rubric
                elif isinstance(self.rubric, (dict, Mapping)):
                    norm_rubric = AssessmentRubric(**dict(self.rubric))
                else:
                    raise KnowledgeBoundaryValidationError()

            object.__setattr__(self, "probe_id", norm_pid)
            object.__setattr__(self, "owner_id", norm_owner)
            object.__setattr__(self, "node_id", norm_node)
            object.__setattr__(self, "target_dimension", self.target_dimension)
            object.__setattr__(self, "format", self.format)
            object.__setattr__(self, "prompt", norm_prompt)
            object.__setattr__(self, "options", norm_options)
            object.__setattr__(self, "requires_reasoning", norm_req_reasoning)
            object.__setattr__(
                self, "reasoning_prompt", norm_reasoning_prompt
            )
            object.__setattr__(self, "rubric", norm_rubric)
        except KnowledgeBoundaryError:
            raise
        except Exception:
            raise KnowledgeBoundaryValidationError() from None

    def __repr__(self) -> str:
        return "DiagnosticProbe()"

    def __str__(self) -> str:
        return "DiagnosticProbe()"

    def to_dict(self) -> dict[str, Any]:
        """Convert probe to deterministic dictionary representation."""
        return {
            "format": self.format,
            "node_id": str(self.node_id),
            "options": list(self.options),
            "owner_id": str(self.owner_id),
            "probe_id": self.probe_id,
            "prompt": self.prompt,
            "reasoning_prompt": self.reasoning_prompt,
            "requires_reasoning": self.requires_reasoning,
            "rubric": {
                "derivation_required": self.rubric.derivation_required,
                "misconception_indicators": list(
                    self.rubric.misconception_indicators
                ),
                "required_concepts": list(self.rubric.required_concepts),
                "retention_targeted": self.rubric.retention_targeted,
                "rubric_text": self.rubric.rubric_text,
                "sound_reasoning_indicators": list(
                    self.rubric.sound_reasoning_indicators
                ),
            }
            if self.rubric
            else None,
            "target_dimension": self.target_dimension,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> DiagnosticProbe:
        """Construct probe from dictionary, rejecting unknown fields."""
        if not isinstance(data, (dict, Mapping)):
            raise KnowledgeBoundaryValidationError()
        allowed = {
            "format",
            "node_id",
            "options",
            "owner_id",
            "probe_id",
            "prompt",
            "reasoning_prompt",
            "requires_reasoning",
            "rubric",
            "target_dimension",
        }
        if set(data.keys()) - allowed:
            raise KnowledgeBoundaryValidationError()
        raw_options = data.get("options", ())
        opts = tuple(raw_options) if isinstance(raw_options, (tuple, list)) else ()
        raw_rubric = data.get("rubric")
        rub = (
            AssessmentRubric(**dict(raw_rubric))
            if isinstance(raw_rubric, (dict, Mapping))
            else raw_rubric
        )
        kwargs = dict(data)
        kwargs["options"] = opts
        kwargs["rubric"] = rub
        return cls(**kwargs)


@dataclass(frozen=True, slots=True, repr=False)
class ProbeResponseEvaluationInput:
    """Explicit response evaluation input updating boundary decision through injected assessment data.

    Attributes:
        owner_id: Strict owner UUID.
        node_id: Concept node UUID.
        probe_id: Probe ID that was answered.
        assessment_outcome: Injected assessment evaluation outcome.
    """

    owner_id: UUID
    node_id: UUID
    probe_id: str
    assessment_outcome: AssessmentEvaluationOutcome

    def __post_init__(self) -> None:
        try:
            norm_owner = _validate_exact_uuid(self.owner_id)
            norm_node = _validate_exact_uuid(self.node_id)
            norm_pid = _validate_strict_str(
                self.probe_id, min_len=1, max_len=128
            )

            outcome = self.assessment_outcome
            if type(outcome) is not AssessmentEvaluationOutcome:
                if type(outcome) is AssessmentOutcome:
                    outcome = outcome
                elif isinstance(outcome, (dict, Mapping)):
                    # Validate dict representation
                    allowed_outcome_keys = {
                        "format",
                        "is_correct",
                        "dimensions",
                        "evidence",
                        "has_reasoning_flaw",
                        "has_sound_partial_reasoning",
                        "uncertainty_detected",
                        "summary",
                    }
                    if set(outcome.keys()) - allowed_outcome_keys:
                        raise KnowledgeBoundaryValidationError()
                    raw_dims = outcome.get("dimensions")
                    if isinstance(raw_dims, (dict, Mapping)):
                        dims_dict: dict[str, DimensionAssessment] = {}
                        for dk in LEARNER_DIMENSIONS:
                            ddata = raw_dims.get(dk)
                            if not isinstance(ddata, (dict, Mapping)):
                                raise KnowledgeBoundaryValidationError()
                            ev_list = [
                                AssessmentEvidence(**e)
                                if isinstance(e, (dict, Mapping))
                                else e
                                for e in ddata.get("evidence", ())
                            ]
                            dims_dict[dk] = DimensionAssessment(
                                dimension=ddata["dimension"],
                                state=ddata["state"],
                                description=ddata.get("description"),
                                evidence=tuple(ev_list),
                                is_uncertain=ddata.get("is_uncertain", False),
                                uncertainty_reason=ddata.get(
                                    "uncertainty_reason", ""
                                ),
                            )
                        parsed_dims = LearnerDimensionsAssessment(**dims_dict)
                    elif type(raw_dims) is LearnerDimensionsAssessment:
                        parsed_dims = raw_dims
                    else:
                        raise KnowledgeBoundaryValidationError()

                    raw_ev = outcome.get("evidence", ())
                    ev_tuple = tuple(
                        AssessmentEvidence(**e)
                        if isinstance(e, (dict, Mapping))
                        else e
                        for e in raw_ev
                    )
                    outcome = AssessmentEvaluationOutcome(
                        format=AssessmentFormat(outcome["format"]),
                        is_correct=outcome["is_correct"],
                        dimensions=parsed_dims,
                        evidence=ev_tuple,
                        has_reasoning_flaw=outcome.get(
                            "has_reasoning_flaw", False
                        ),
                        has_sound_partial_reasoning=outcome.get(
                            "has_sound_partial_reasoning", False
                        ),
                        uncertainty_detected=outcome.get(
                            "uncertainty_detected", False
                        ),
                        summary=outcome.get("summary", ""),
                    )
                else:
                    raise KnowledgeBoundaryValidationError()

            object.__setattr__(self, "owner_id", norm_owner)
            object.__setattr__(self, "node_id", norm_node)
            object.__setattr__(self, "probe_id", norm_pid)
            object.__setattr__(self, "assessment_outcome", outcome)
        except KnowledgeBoundaryError:
            raise
        except Exception:
            raise KnowledgeBoundaryValidationError() from None

    def __repr__(self) -> str:
        return "ProbeResponseEvaluationInput()"

    def __str__(self) -> str:
        return "ProbeResponseEvaluationInput()"

    def to_dict(self) -> dict[str, Any]:
        """Convert response input to dictionary representation."""
        o = self.assessment_outcome
        dims_dict = {}
        for d in LEARNER_DIMENSIONS:
            da = getattr(o.dimensions, d)
            dims_dict[d] = {
                "description": da.description,
                "dimension": da.dimension,
                "evidence": [
                    {
                        "dimension": ev.dimension,
                        "is_sound": ev.is_sound,
                        "observation": ev.observation,
                        "source_quote": ev.source_quote,
                    }
                    for ev in da.evidence
                ],
                "is_uncertain": da.is_uncertain,
                "state": da.state,
                "uncertainty_reason": da.uncertainty_reason,
            }
        return {
            "assessment_outcome": {
                "dimensions": dims_dict,
                "evidence": [
                    {
                        "dimension": ev.dimension,
                        "is_sound": ev.is_sound,
                        "observation": ev.observation,
                        "source_quote": ev.source_quote,
                    }
                    for ev in o.evidence
                ],
                "format": o.format.value,
                "has_reasoning_flaw": o.has_reasoning_flaw,
                "has_sound_partial_reasoning": o.has_sound_partial_reasoning,
                "is_correct": o.is_correct,
                "summary": o.summary,
                "uncertainty_detected": o.uncertainty_detected,
            },
            "node_id": str(self.node_id),
            "owner_id": str(self.owner_id),
            "probe_id": self.probe_id,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> ProbeResponseEvaluationInput:
        """Construct response input from dictionary, rejecting unknown fields."""
        if not isinstance(data, (dict, Mapping)):
            raise KnowledgeBoundaryValidationError()
        allowed = {
            "assessment_outcome",
            "node_id",
            "owner_id",
            "probe_id",
        }
        if set(data.keys()) - allowed:
            raise KnowledgeBoundaryValidationError()
        return cls(**dict(data))


ResponseEvaluationInput = ProbeResponseEvaluationInput


@dataclass(frozen=True, slots=True, repr=False)
class BoundaryResumeMetadata:
    """Immutable resume metadata preserving probe history and deterministic state.

    Attributes:
        schema_version: Schema format version.
        owner_id: Strict owner UUID.
        node_id: Concept node UUID.
        probe_history: Deterministically ordered tuple of previously administered probe IDs.
        decision: Current KnowledgeBoundaryDecision value string.
        active_probe_id: Optional ID of the currently active probe waiting for learner response.
    """

    schema_version: int = SCHEMA_VERSION
    owner_id: UUID = ...  # type: ignore[assignment]
    node_id: UUID = ...  # type: ignore[assignment]
    probe_history: tuple[str, ...] = ()
    decision: str = KnowledgeBoundaryDecision.PROBE_NEEDED.value
    active_probe_id: str | None = None

    def __post_init__(self) -> None:
        try:
            norm_ver = _validate_strict_int(
                self.schema_version, min_val=1, max_val=100
            )
            norm_owner = _validate_exact_uuid(self.owner_id)
            norm_node = _validate_exact_uuid(self.node_id)
            if type(self.probe_history) not in (tuple, list):
                raise KnowledgeBoundaryValidationError()
            if len(self.probe_history) > MAX_PROBE_HISTORY:
                raise KnowledgeBoundaryValidationError()

            val_hist: list[str] = []
            for p in self.probe_history:
                norm_p = _validate_strict_str(p, min_len=1, max_len=128)
                if norm_p not in val_hist:
                    val_hist.append(norm_p)

            if type(self.decision) is not str or self.decision not in (
                "known",
                "unknown",
                "uncertain",
                "probe_needed",
            ):
                raise KnowledgeBoundaryValidationError()

            norm_active: str | None = None
            if self.active_probe_id is not None:
                norm_active = _validate_strict_str(
                    self.active_probe_id, min_len=1, max_len=128
                )

            object.__setattr__(self, "schema_version", norm_ver)
            object.__setattr__(self, "owner_id", norm_owner)
            object.__setattr__(self, "node_id", norm_node)
            object.__setattr__(self, "probe_history", tuple(val_hist))
            object.__setattr__(self, "decision", self.decision)
            object.__setattr__(self, "active_probe_id", norm_active)
        except KnowledgeBoundaryError:
            raise
        except Exception:
            raise KnowledgeBoundaryValidationError() from None

    def __repr__(self) -> str:
        return "BoundaryResumeMetadata()"

    def __str__(self) -> str:
        return "BoundaryResumeMetadata()"

    def to_dict(self) -> dict[str, Any]:
        """Convert resume metadata to deterministic dictionary representation."""
        return {
            "active_probe_id": self.active_probe_id,
            "decision": self.decision,
            "node_id": str(self.node_id),
            "owner_id": str(self.owner_id),
            "probe_history": list(self.probe_history),
            "schema_version": self.schema_version,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> BoundaryResumeMetadata:
        """Construct resume metadata from dictionary, rejecting unknown fields."""
        if not isinstance(data, (dict, Mapping)):
            raise KnowledgeBoundaryValidationError()
        allowed = {
            "active_probe_id",
            "decision",
            "node_id",
            "owner_id",
            "probe_history",
            "schema_version",
        }
        if set(data.keys()) - allowed:
            raise KnowledgeBoundaryValidationError()
        raw_hist = data.get("probe_history", ())
        hist = tuple(raw_hist) if isinstance(raw_hist, (tuple, list)) else ()
        kwargs = dict(data)
        kwargs["probe_history"] = hist
        return cls(**kwargs)


@dataclass(frozen=True, slots=True, repr=False)
class KnowledgeBoundaryEvaluationRequest:
    """Immutable request for knowledge-boundary evaluation of a frontier node.

    Attributes:
        owner_id: Strict owner UUID.
        node: Frontier concept node.
        dimensions: Five-dimensional learner state on this node.
        probe_history: Deterministic tuple of previously administered probe IDs.
        response_evaluation: Optional injected assessment outcome updating state.
        confidence_threshold: Minimum confidence score required to confirm mastery.
        uncertainty_threshold: Threshold above which state is deemed uncertain.
        max_probes: Maximum number of diagnostic probes permitted for this node.
        preferred_format: Preferred probe format ('mcq' or 'free_response').
    """

    owner_id: UUID
    node: KnowledgeBoundaryNode
    dimensions: BoundaryLearnerDimensions
    probe_history: tuple[str, ...] = ()
    response_evaluation: ProbeResponseEvaluationInput | None = None
    confidence_threshold: float = DEFAULT_CONFIDENCE_THRESHOLD
    uncertainty_threshold: float = DEFAULT_UNCERTAINTY_THRESHOLD
    max_probes: int = DEFAULT_MAX_PROBES
    preferred_format: str = "mcq"

    def __post_init__(self) -> None:
        try:
            norm_owner = _validate_exact_uuid(self.owner_id)
            if type(self.node) is not KnowledgeBoundaryNode:
                raise KnowledgeBoundaryValidationError()
            if self.node.owner_id != norm_owner:
                raise KnowledgeBoundaryValidationError()

            if type(self.dimensions) is not BoundaryLearnerDimensions:
                raise KnowledgeBoundaryValidationError()

            if type(self.probe_history) not in (tuple, list):
                raise KnowledgeBoundaryValidationError()
            if len(self.probe_history) > MAX_PROBE_HISTORY:
                raise KnowledgeBoundaryValidationError()

            val_hist: list[str] = []
            for p in self.probe_history:
                norm_p = _validate_strict_str(p, min_len=1, max_len=128)
                if norm_p not in val_hist:
                    val_hist.append(norm_p)

            norm_resp: ProbeResponseEvaluationInput | None = None
            if self.response_evaluation is not None:
                if type(self.response_evaluation) is not ProbeResponseEvaluationInput:
                    raise KnowledgeBoundaryValidationError()
                if self.response_evaluation.owner_id != norm_owner:
                    raise KnowledgeBoundaryValidationError()
                if self.response_evaluation.node_id != self.node.node_id:
                    raise KnowledgeBoundaryValidationError()
                norm_resp = self.response_evaluation

            norm_conf = _validate_strict_float(
                self.confidence_threshold, min_val=0.0, max_val=1.0
            )
            norm_unc = _validate_strict_float(
                self.uncertainty_threshold, min_val=0.0, max_val=1.0
            )
            norm_max_probes = _validate_strict_int(
                self.max_probes, min_val=1, max_val=MAX_MAX_PROBES
            )

            if type(self.preferred_format) is not str or self.preferred_format not in (
                "mcq",
                "free_response",
            ):
                raise KnowledgeBoundaryValidationError()

            object.__setattr__(self, "owner_id", norm_owner)
            object.__setattr__(self, "node", self.node)
            object.__setattr__(self, "dimensions", self.dimensions)
            object.__setattr__(self, "probe_history", tuple(val_hist))
            object.__setattr__(self, "response_evaluation", norm_resp)
            object.__setattr__(self, "confidence_threshold", norm_conf)
            object.__setattr__(self, "uncertainty_threshold", norm_unc)
            object.__setattr__(self, "max_probes", norm_max_probes)
            object.__setattr__(self, "preferred_format", self.preferred_format)
        except KnowledgeBoundaryError:
            raise
        except Exception:
            raise KnowledgeBoundaryValidationError() from None

    def __repr__(self) -> str:
        return "KnowledgeBoundaryEvaluationRequest()"

    def __str__(self) -> str:
        return "KnowledgeBoundaryEvaluationRequest()"

    def to_dict(self) -> dict[str, Any]:
        """Convert request to deterministic dictionary representation."""
        return {
            "confidence_threshold": self.confidence_threshold,
            "dimensions": self.dimensions.to_dict(),
            "max_probes": self.max_probes,
            "node": self.node.to_dict(),
            "owner_id": str(self.owner_id),
            "preferred_format": self.preferred_format,
            "probe_history": list(self.probe_history),
            "response_evaluation": self.response_evaluation.to_dict()
            if self.response_evaluation
            else None,
            "uncertainty_threshold": self.uncertainty_threshold,
        }

    @classmethod
    def from_dict(
        cls, data: Mapping[str, Any]
    ) -> KnowledgeBoundaryEvaluationRequest:
        """Construct request from dictionary, rejecting unknown fields."""
        if not isinstance(data, (dict, Mapping)):
            raise KnowledgeBoundaryValidationError()
        allowed = {
            "confidence_threshold",
            "dimensions",
            "max_probes",
            "node",
            "owner_id",
            "preferred_format",
            "probe_history",
            "response_evaluation",
            "uncertainty_threshold",
        }
        if set(data.keys()) - allowed:
            raise KnowledgeBoundaryValidationError()
        raw_node = data["node"]
        node = (
            KnowledgeBoundaryNode.from_dict(raw_node)
            if isinstance(raw_node, (dict, Mapping))
            else raw_node
        )
        raw_dims = data["dimensions"]
        dims = (
            BoundaryLearnerDimensions.from_dict(raw_dims)
            if isinstance(raw_dims, (dict, Mapping))
            else raw_dims
        )
        raw_hist = data.get("probe_history", ())
        hist = tuple(raw_hist) if isinstance(raw_hist, (tuple, list)) else ()
        raw_resp = data.get("response_evaluation")
        resp = (
            ProbeResponseEvaluationInput.from_dict(raw_resp)
            if isinstance(raw_resp, (dict, Mapping))
            else raw_resp
        )
        kwargs = dict(data)
        kwargs["node"] = node
        kwargs["dimensions"] = dims
        kwargs["probe_history"] = hist
        kwargs["response_evaluation"] = resp
        return cls(**kwargs)


KnowledgeBoundaryRequest = KnowledgeBoundaryEvaluationRequest


@dataclass(frozen=True, slots=True, repr=False)
class KnowledgeBoundaryEvaluationResult:
    """Immutable result of deterministic knowledge boundary evaluation.

    Attributes:
        owner_id: Strict owner UUID.
        node_id: Concept node UUID.
        decision: Evaluated KnowledgeBoundaryDecision.
        dimensions: Updated five-dimensional learner assessment state.
        active_probe: Optional diagnostic probe generated when decision is 'probe_needed'.
        probe_history: Deterministic tuple of administered probe IDs.
        is_known: Whether learner understanding has reached the edge of existing knowledge.
        is_uncertain: Whether uncertainty remains in learner understanding.
        reasoning_summary: Sanitized summary explanation of the boundary decision.
        resume_metadata: Resumable metadata containing probe history and state.
    """

    owner_id: UUID
    node_id: UUID
    decision: KnowledgeBoundaryDecision
    dimensions: BoundaryLearnerDimensions
    active_probe: DiagnosticProbe | None = None
    probe_history: tuple[str, ...] = ()
    is_known: bool = False
    is_uncertain: bool = False
    reasoning_summary: str = ""
    resume_metadata: BoundaryResumeMetadata = ...  # type: ignore[assignment]

    def __post_init__(self) -> None:
        try:
            norm_owner = _validate_exact_uuid(self.owner_id)
            norm_node = _validate_exact_uuid(self.node_id)
            if not isinstance(self.decision, KnowledgeBoundaryDecision):
                raise KnowledgeBoundaryValidationError()
            if type(self.dimensions) is not BoundaryLearnerDimensions:
                raise KnowledgeBoundaryValidationError()

            norm_probe: DiagnosticProbe | None = None
            if self.active_probe is not None:
                if type(self.active_probe) is not DiagnosticProbe:
                    raise KnowledgeBoundaryValidationError()
                if self.active_probe.owner_id != norm_owner:
                    raise KnowledgeBoundaryValidationError()
                if self.active_probe.node_id != norm_node:
                    raise KnowledgeBoundaryValidationError()
                norm_probe = self.active_probe

            if type(self.probe_history) not in (tuple, list):
                raise KnowledgeBoundaryValidationError()

            norm_is_known = _validate_strict_bool(self.is_known)
            norm_is_unc = _validate_strict_bool(self.is_uncertain)
            norm_summary = _validate_strict_str(
                self.reasoning_summary,
                min_len=0,
                max_len=1024,
                allow_whitespace_only=True,
            )

            res_meta = self.resume_metadata
            if type(res_meta) is not BoundaryResumeMetadata:
                if isinstance(res_meta, (dict, Mapping)):
                    res_meta = BoundaryResumeMetadata.from_dict(res_meta)
                else:
                    res_meta = BoundaryResumeMetadata(
                        schema_version=SCHEMA_VERSION,
                        owner_id=norm_owner,
                        node_id=norm_node,
                        probe_history=tuple(self.probe_history),
                        decision=self.decision.value,
                        active_probe_id=norm_probe.probe_id if norm_probe else None,
                    )

            if res_meta.owner_id != norm_owner or res_meta.node_id != norm_node:
                raise KnowledgeBoundaryValidationError()

            object.__setattr__(self, "owner_id", norm_owner)
            object.__setattr__(self, "node_id", norm_node)
            object.__setattr__(self, "decision", self.decision)
            object.__setattr__(self, "dimensions", self.dimensions)
            object.__setattr__(self, "active_probe", norm_probe)
            object.__setattr__(self, "probe_history", tuple(self.probe_history))
            object.__setattr__(self, "is_known", norm_is_known)
            object.__setattr__(self, "is_uncertain", norm_is_unc)
            object.__setattr__(self, "reasoning_summary", norm_summary)
            object.__setattr__(self, "resume_metadata", res_meta)
        except KnowledgeBoundaryError:
            raise
        except Exception:
            raise KnowledgeBoundaryValidationError() from None

    def __repr__(self) -> str:
        return "KnowledgeBoundaryEvaluationResult()"

    def __str__(self) -> str:
        return "KnowledgeBoundaryEvaluationResult()"

    def to_dict(self) -> dict[str, Any]:
        """Convert evaluation result to deterministic dictionary representation."""
        return {
            "active_probe": self.active_probe.to_dict()
            if self.active_probe
            else None,
            "decision": self.decision.value,
            "dimensions": self.dimensions.to_dict(),
            "is_known": self.is_known,
            "is_uncertain": self.is_uncertain,
            "node_id": str(self.node_id),
            "owner_id": str(self.owner_id),
            "probe_history": list(self.probe_history),
            "reasoning_summary": self.reasoning_summary,
            "resume_metadata": self.resume_metadata.to_dict(),
        }

    @classmethod
    def from_dict(
        cls, data: Mapping[str, Any]
    ) -> KnowledgeBoundaryEvaluationResult:
        """Construct evaluation result from dictionary, rejecting unknown fields."""
        if not isinstance(data, (dict, Mapping)):
            raise KnowledgeBoundaryValidationError()
        allowed = {
            "active_probe",
            "decision",
            "dimensions",
            "is_known",
            "is_uncertain",
            "node_id",
            "owner_id",
            "probe_history",
            "reasoning_summary",
            "resume_metadata",
        }
        if set(data.keys()) - allowed:
            raise KnowledgeBoundaryValidationError()
        raw_probe = data.get("active_probe")
        probe = (
            DiagnosticProbe.from_dict(raw_probe)
            if isinstance(raw_probe, (dict, Mapping))
            else raw_probe
        )
        raw_dims = data["dimensions"]
        dims = (
            BoundaryLearnerDimensions.from_dict(raw_dims)
            if isinstance(raw_dims, (dict, Mapping))
            else raw_dims
        )
        raw_hist = data.get("probe_history", ())
        hist = tuple(raw_hist) if isinstance(raw_hist, (tuple, list)) else ()
        raw_meta = data.get("resume_metadata")
        meta = (
            BoundaryResumeMetadata.from_dict(raw_meta)
            if isinstance(raw_meta, (dict, Mapping))
            else raw_meta
        )
        dec_val = data["decision"]
        try:
            decision = (
                KnowledgeBoundaryDecision(dec_val)
                if not isinstance(dec_val, KnowledgeBoundaryDecision)
                else dec_val
            )
        except ValueError:
            raise KnowledgeBoundaryValidationError() from None

        kwargs = dict(data)
        kwargs["active_probe"] = probe
        kwargs["decision"] = decision
        kwargs["dimensions"] = dims
        kwargs["probe_history"] = hist
        kwargs["resume_metadata"] = meta
        return cls(**kwargs)


KnowledgeBoundaryResult = KnowledgeBoundaryEvaluationResult


# =============================================================================
# Diagnostic Probe Generation
# =============================================================================


def _derive_stable_probe_id(
    owner_id: UUID,
    node_id: UUID,
    canonical_key: str,
    target_dimension: str,
    format: str,
    probe_index: int = 0,
) -> str:
    """Deterministically derive a stable, sanitized diagnostic probe ID."""
    seed = f"{owner_id}:{node_id}:{canonical_key}:{target_dimension}:{format}:{probe_index}"
    digest = hashlib.sha256(seed.encode("utf-8")).hexdigest()[:16]
    return f"prb_{digest}"


def generate_diagnostic_probe(
    node: KnowledgeBoundaryNode,
    target_dimension: str,
    format: str = "mcq",
    probe_index: int = 0,
) -> DiagnosticProbe:
    """Generate a bounded diagnostic probe targeting a learner dimension for a concept node.

    Never calls a provider or guesses answers. Generates deterministic question prompts,
    MCQ options (if MCQ), and rubric metadata with stable probe IDs.
    """
    if type(node) is not KnowledgeBoundaryNode:
        raise KnowledgeBoundaryValidationError()
    if (
        type(target_dimension) is not str
        or target_dimension not in LEARNER_DIMENSIONS
    ):
        raise KnowledgeBoundaryValidationError()
    if type(format) is not str or format not in ("mcq", "free_response"):
        raise KnowledgeBoundaryValidationError()
    if type(probe_index) is not int or isinstance(probe_index, bool) or probe_index < 0:
        raise KnowledgeBoundaryValidationError()

    probe_id = _derive_stable_probe_id(
        node.owner_id,
        node.node_id,
        node.canonical_key,
        target_dimension,
        format,
        probe_index,
    )

    title = node.title

    # Deterministic prompts per dimension
    if target_dimension == "recognition":
        mcq_prompt = (
            f"Which of the following statements most accurately defines '{title}'?"
        )
        fr_prompt = (
            f"Define the concept of '{title}' and identify its primary characteristics."
        )
        options = (
            f"The primary defining formulation and standard properties of {title}.",
            f"An indirect consequence secondary to the foundational definition of {title}.",
            f"A contrasting formulation describing distinct phenomena unrelated to {title}.",
            f"An approximate heuristic that does not capture the essential definition of {title}.",
        )
    elif target_dimension == "conceptual_intuition":
        mcq_prompt = (
            f"What is the underlying conceptual mechanism and intuition behind '{title}'?"
        )
        fr_prompt = (
            f"Explain the intuitive mechanism and conceptual meaning of '{title}' in your own words."
        )
        options = (
            f"The core intuitive principle explaining why {title} holds across physical scenarios.",
            f"A common misconception assuming {title} operates via superficial effects.",
            f"A description focusing purely on nomenclature without causal intuition.",
            f"An inverted causal relationship misinterpreting {title}.",
        )
    elif target_dimension == "formal_derivation":
        mcq_prompt = (
            f"Which formal mathematical relationship correctly expresses the derivation of '{title}'?"
        )
        fr_prompt = (
            f"Outline the formal derivation and constitutive equations governing '{title}'."
        )
        options = (
            f"The canonical governing equation and rigorous derivation steps for {title}.",
            f"A dimensional inconsistency missing critical scaling factors for {title}.",
            f"An empirical approximation valid only in extreme unphysical limits.",
            f"An unrelated theorem erroneously substituted for {title}.",
        )
    elif target_dimension == "problem_solving":
        mcq_prompt = (
            f"When applying '{title}' to solve a novel concrete problem, what is the sound approach?"
        )
        fr_prompt = (
            f"Describe how you would systematically apply '{title}' to analyze and solve a problem."
        )
        options = (
            f"Correctly applying boundary conditions and the governing principles of {title}.",
            f"Applying {title} without checking required domain validity or boundary assumptions.",
            f"Using an invalid conservation premise incompatible with {title}.",
            f"Guessing an empirical outcome without methodical deduction from {title}.",
        )
    else:  # retention
        mcq_prompt = (
            f"How does '{title}' relate to and reinforce its foundational prerequisites?"
        )
        fr_prompt = (
            f"Summarize the essential retention points of '{title}' and its prerequisite connections."
        )
        options = (
            f"Directly building upon verified prerequisite concepts to ground {title}.",
            f"Treating {title} as an isolated fact disconnected from earlier principles.",
            f"Confusing {title} with an earlier distinct prerequisite.",
            f"Assuming prerequisite principles are superseded and invalid under {title}.",
        )

    prompt = mcq_prompt if format == "mcq" else fr_prompt
    probe_options = options if format == "mcq" else ()

    rubric = AssessmentRubric(
        rubric_text=f"Diagnostic rubric for {target_dimension} on concept '{title}'.",
        required_concepts=(title,),
        sound_reasoning_indicators=(
            "sound reasoning",
            "valid deduction",
            "correct principle",
            "sound intermediate step",
        ),
        misconception_indicators=(
            "flawed reasoning",
            "misconception",
            "incorrect premise",
            "invalid deduction",
        ),
        derivation_required=(target_dimension == "formal_derivation"),
        retention_targeted=(target_dimension == "retention"),
    )

    reasoning_prompt = (
        f"Explain your detailed reasoning and principles applied regarding '{title}'."
    )

    return DiagnosticProbe(
        probe_id=probe_id,
        owner_id=node.owner_id,
        node_id=node.node_id,
        target_dimension=target_dimension,
        format=format,
        prompt=prompt,
        options=probe_options,
        requires_reasoning=True,
        reasoning_prompt=reasoning_prompt,
        rubric=rubric,
    )


# =============================================================================
# Core Knowledge-Boundary Evaluator
# =============================================================================


def evaluate_knowledge_boundary(
    request: KnowledgeBoundaryEvaluationRequest | None = None,
    *,
    owner_id: UUID | None = None,
    node: KnowledgeBoundaryNode | Any = None,
    dimensions: BoundaryLearnerDimensions | None = None,
    probe_history: Sequence[str] = (),
    response_evaluation: ProbeResponseEvaluationInput | None = None,
    confidence_threshold: float = DEFAULT_CONFIDENCE_THRESHOLD,
    uncertainty_threshold: float = DEFAULT_UNCERTAINTY_THRESHOLD,
    max_probes: int = DEFAULT_MAX_PROBES,
    preferred_format: str = "mcq",
) -> KnowledgeBoundaryEvaluationResult:
    """Pure, deterministic evaluation of the learner's knowledge boundary for a frontier node.

    Evaluates whether the node is:
    - 'known': Verified mastery across all applicable dimensions with sound evidence and no uncertainty.
    - 'unknown': Assessed lack of understanding, flawed reasoning, or failure.
    - 'uncertain': Inconclusive or conflicting understanding with preserved uncertainty when probes cannot continue.
    - 'probe_needed': Diagnostic probe generated to query the learner and locate the boundary edge.

    Rules:
    - Missing, unknown, or not_applicable evidence is NEVER treated as mastery.
    - Assessed evidence requires bounded meaningful observations/reasoning.
    - Uncertainty is strictly preserved.
    - Response evaluation updates decisions strictly through injected assessment outcome data.
    - Probes are never repeated.
    """
    if request is None:
        if owner_id is None or node is None or dimensions is None:
            raise KnowledgeBoundaryValidationError()
        request = KnowledgeBoundaryEvaluationRequest(
            owner_id=owner_id,
            node=node,
            dimensions=dimensions,
            probe_history=tuple(probe_history),
            response_evaluation=response_evaluation,
            confidence_threshold=confidence_threshold,
            uncertainty_threshold=uncertainty_threshold,
            max_probes=max_probes,
            preferred_format=preferred_format,
        )
    elif type(request) is not KnowledgeBoundaryEvaluationRequest:
        raise KnowledgeBoundaryValidationError()

    cur_dimensions = request.dimensions
    probe_hist = list(request.probe_history)
    applicable_dims = request.node.applicable_dimensions

    # 1. Process explicit response evaluation if provided
    if request.response_evaluation is not None:
        resp = request.response_evaluation
        if resp.probe_id in probe_hist:
            # Deterministic no-repeat enforcement: re-evaluating an already answered probe is invalid
            raise KnowledgeBoundaryValidationError()
        probe_hist.append(resp.probe_id)

        outcome = resp.assessment_outcome
        dim_map: dict[str, BoundaryDimensionAssessment] = {
            d: cur_dimensions[d] for d in LEARNER_DIMENSIONS
        }

        # Update dimensions from injected outcome data
        for d in applicable_dims:
            out_dim = getattr(outcome.dimensions, d, None)
            if out_dim is not None and out_dim.state == "assessed":
                existing_dim = cur_dimensions[d]
                existing_ev = list(existing_dim.evidence)

                for ev in out_dim.evidence:
                    b_ev = BoundaryEvidence(
                        dimension=ev.dimension,
                        observation=ev.observation,
                        is_sound=ev.is_sound,
                        source_quote=ev.source_quote,
                    )
                    if b_ev not in existing_ev:
                        existing_ev.append(b_ev)

                # Collect all evidence from outcome itself matching this dimension
                for ev in outcome.evidence:
                    if ev.dimension == d:
                        b_ev = BoundaryEvidence(
                            dimension=ev.dimension,
                            observation=ev.observation,
                            is_sound=ev.is_sound,
                            source_quote=ev.source_quote,
                        )
                        if b_ev not in existing_ev:
                            existing_ev.append(b_ev)

                # Determine updated qualitative state
                has_flaw = (
                    outcome.has_reasoning_flaw
                    or not outcome.is_correct
                    or any(not e.is_sound for e in existing_ev)
                )
                is_unc = (
                    outcome.uncertainty_detected
                    or out_dim.is_uncertain
                    or existing_dim.is_uncertain
                )
                unc_reason = (
                    out_dim.uncertainty_reason
                    or existing_dim.uncertainty_reason
                    or ("Uncertainty detected in assessment outcome" if is_unc else "")
                )

                conf = (
                    0.0
                    if has_flaw
                    else (
                        0.5
                        if is_unc
                        else 1.0
                    )
                )

                desc = (
                    out_dim.description
                    or existing_dim.description
                    or f"Assessed {d} based on diagnostic response"
                )

                dim_map[d] = BoundaryDimensionAssessment(
                    dimension=d,
                    state="assessed",
                    description=desc,
                    evidence=tuple(existing_ev),
                    is_uncertain=is_unc,
                    uncertainty_reason=unc_reason,
                    confidence=conf,
                )

        cur_dimensions = BoundaryLearnerDimensions(**dim_map)

    # 2. Evaluate current dimensional state
    has_flawed_reasoning = False
    has_uncertainty = False
    all_assessed_and_sound = True
    unassessed_or_unknown: list[str] = []
    uncertain_dims: list[str] = []

    for d in applicable_dims:
        dim_state = cur_dimensions[d]

        # Missing / unknown / not_applicable evidence is NEVER mastery
        if dim_state.state != "assessed":
            all_assessed_and_sound = False
            unassessed_or_unknown.append(d)
            if dim_state.is_uncertain:
                has_uncertainty = True
                uncertain_dims.append(d)
            continue

        # Assessed dimension analysis
        dim_has_flaw = (
            any(not e.is_sound for e in dim_state.evidence)
            or (dim_state.confidence is not None and dim_state.confidence < 0.2)
        )
        if dim_has_flaw:
            has_flawed_reasoning = True
            all_assessed_and_sound = False

        dim_is_unc = (
            dim_state.is_uncertain
            or (
                dim_state.confidence is not None
                and dim_state.confidence < request.confidence_threshold
            )
        )
        if dim_is_unc:
            has_uncertainty = True
            all_assessed_and_sound = False
            uncertain_dims.append(d)

    # 3. Decision determination
    # Case A: Demonstrated Flawed Reasoning / Failure -> UNKNOWN
    if has_flawed_reasoning:
        decision = KnowledgeBoundaryDecision.UNKNOWN
        is_known = False
        is_uncertain = False
        active_probe = None
        summary = "Learner demonstrated flawed reasoning or misconceptions on concept."

    # Case B: All applicable dimensions verified assessed and sound -> KNOWN
    elif all_assessed_and_sound:
        decision = KnowledgeBoundaryDecision.KNOWN
        is_known = True
        is_uncertain = False
        active_probe = None
        summary = "Learner demonstrated verified mastery across all applicable dimensions."

    # Case C: Information missing, unknown, or uncertain -> Attempt diagnostic probe
    else:
        # Determine candidate target dimensions for probing
        # Prioritize unknown/unassessed dimensions first, then uncertain dimensions
        candidate_dims = [d for d in unassessed_or_unknown if d in applicable_dims]
        for d in uncertain_dims:
            if d not in candidate_dims and d in applicable_dims:
                candidate_dims.append(d)

        active_probe = None
        # Check probe budget
        if len(probe_hist) < request.max_probes and candidate_dims:
            # Deterministically find next unadministered probe
            for target_dim in candidate_dims:
                # Try preferred format, then alternate format
                formats = (
                    (request.preferred_format, "free_response")
                    if request.preferred_format == "mcq"
                    else (request.preferred_format, "mcq")
                )
                for fmt in formats:
                    for idx in range(3):
                        cand_probe = generate_diagnostic_probe(
                            node=request.node,
                            target_dimension=target_dim,
                            format=fmt,
                            probe_index=idx,
                        )
                        if cand_probe.probe_id not in probe_hist:
                            active_probe = cand_probe
                            break
                    if active_probe is not None:
                        break
                if active_probe is not None:
                    break

        if active_probe is not None:
            decision = KnowledgeBoundaryDecision.PROBE_NEEDED
            is_known = False
            is_uncertain = has_uncertainty
            summary = (
                f"Diagnostic probe needed for dimension '{active_probe.target_dimension}'."
            )
        else:
            # Probes exhausted or budget reached without mastery
            if has_uncertainty:
                decision = KnowledgeBoundaryDecision.UNCERTAIN
                is_known = False
                is_uncertain = True
                summary = (
                    "Uncertainty remains and probe budget or candidate probes exhausted."
                )
            else:
                decision = KnowledgeBoundaryDecision.UNKNOWN
                is_known = False
                is_uncertain = False
                summary = (
                    "Learner understanding unknown and probe budget or candidate probes exhausted."
                )

    resume_metadata = BoundaryResumeMetadata(
        schema_version=SCHEMA_VERSION,
        owner_id=request.owner_id,
        node_id=request.node.node_id,
        probe_history=tuple(probe_hist),
        decision=decision.value,
        active_probe_id=active_probe.probe_id if active_probe else None,
    )

    return KnowledgeBoundaryEvaluationResult(
        owner_id=request.owner_id,
        node_id=request.node.node_id,
        decision=decision,
        dimensions=cur_dimensions,
        active_probe=active_probe,
        probe_history=tuple(probe_hist),
        is_known=is_known,
        is_uncertain=is_uncertain,
        reasoning_summary=summary,
        resume_metadata=resume_metadata,
    )


evaluate = evaluate_knowledge_boundary


# =============================================================================
# Serialization and Resume Validation
# =============================================================================


def serialize_boundary_result(result: KnowledgeBoundaryEvaluationResult) -> str:
    """Deterministically serialize KnowledgeBoundaryEvaluationResult to canonical JSON."""
    if type(result) is not KnowledgeBoundaryEvaluationResult:
        raise KnowledgeBoundaryValidationError()
    return json.dumps(result.to_dict(), sort_keys=True, separators=(",", ":"))


def deserialize_boundary_result(json_str: str) -> KnowledgeBoundaryEvaluationResult:
    """Deterministically deserialize KnowledgeBoundaryEvaluationResult from JSON string."""
    if type(json_str) is not str or isinstance(json_str, bool):
        raise KnowledgeBoundaryValidationError()
    try:
        data = json.loads(json_str)
    except Exception:
        raise KnowledgeBoundaryValidationError() from None
    return KnowledgeBoundaryEvaluationResult.from_dict(data)


def serialize_resume_state(metadata: BoundaryResumeMetadata) -> str:
    """Deterministically serialize BoundaryResumeMetadata to canonical JSON."""
    if type(metadata) is not BoundaryResumeMetadata:
        raise KnowledgeBoundaryValidationError()
    return json.dumps(metadata.to_dict(), sort_keys=True, separators=(",", ":"))


def deserialize_resume_state(json_str: str) -> BoundaryResumeMetadata:
    """Deterministically deserialize BoundaryResumeMetadata from JSON string."""
    if type(json_str) is not str or isinstance(json_str, bool):
        raise KnowledgeBoundaryValidationError()
    try:
        data = json.loads(json_str)
    except Exception:
        raise KnowledgeBoundaryValidationError() from None
    return BoundaryResumeMetadata.from_dict(data)


def validate_resume_compatibility(
    metadata: BoundaryResumeMetadata,
    owner_id: UUID,
    node_id: UUID,
) -> None:
    """Validate that resume metadata matches expected schema version, owner, and node."""
    if type(metadata) is not BoundaryResumeMetadata:
        raise KnowledgeBoundaryValidationError()
    norm_owner = _validate_exact_uuid(owner_id)
    norm_node = _validate_exact_uuid(node_id)

    if metadata.schema_version != SCHEMA_VERSION:
        raise KnowledgeBoundaryValidationError()
    if metadata.owner_id != norm_owner:
        raise KnowledgeBoundaryValidationError()
    if metadata.node_id != norm_node:
        raise KnowledgeBoundaryValidationError()
